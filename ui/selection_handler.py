import re
from html import escape, unescape
from concurrent.futures import ThreadPoolExecutor
from PySide6.QtCore import QObject, QTimer, Signal, Slot
from PySide6.QtGui import QTextCursor
from core.config import logger
from core.translator import (
    choose_google_translation_args,
    google_translate_candidates,
)

from ui.theme import theme_palette

_SELECTION_LOOKUP_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="sel-hl")

# 仅在提取“长句降级单字”时过滤高频结构虚字；若主译文本身就是单字（如 and -> “和”），则允许正常匹配
_NOISE_SINGLE_CHARS = {"的", "地", "得", "了", "着", "过", "a", "A", "I"}


def build_highlight_candidates(
    source_text: str,
    translated_candidates: list[str] | tuple[str, ...],
) -> list[str]:
    """构建选词高亮的候选词列表，按完整度与长度从高到低排列。"""
    tiers: list[list[str]] = [[], [], []]
    seen: set[str] = set()

    src_words = re.findall(r"[A-Za-z0-9_+-]+", source_text or "")
    is_single_word_selection = len(src_words) <= 1 and len((source_text or "").strip()) <= 24

    def _add(tier_idx: int, item: str, allow_single_zh: bool = False):
        if not item:
            return
        w = item.strip()
        if not w or w in seen:
            return
        if len(w) == 1:
            if w in _NOISE_SINGLE_CHARS:
                return
            if not allow_single_zh and w in {"是", "在", "和", "与", "或", "有", "把", "被"}:
                return
        seen.add(w)
        tiers[tier_idx].append(w)

    # Tier 0: 完整主译文、备选译文与词典同义词
    for idx, raw in enumerate(translated_candidates):
        if not raw:
            continue
        _add(0, raw, allow_single_zh=(idx == 0 or is_single_word_selection))
        if len(raw) > 1 and not re.search(r"[一-鿿]", raw):
            clean_en = re.sub(
                r'^[.,\/#!$%\^&\*;:{}=\-_`~()?]+|[.,\/#!$%\^&\*;:{}=\-_`~()?]+$',
                "",
                raw.strip(),
            )
            _add(0, clean_en, allow_single_zh=False)

    # Tier 1: 原文词本身
    if source_text:
        clean_src = re.sub(
            r'^[.,\/#!$%\^&\*;:{}=\-_`~()?]+|[.,\/#!$%\^&\*;:{}=\-_`~()?]+$',
            "",
            source_text.strip(),
        )
        if len(source_text.strip()) >= 2:
            _add(1, source_text)
        if len(clean_src) >= 2:
            _add(1, clean_src)

    # Tier 2: 提取主译文中 2~6 字的连续中文前缀/核心子串作为降级高亮候选
    if translated_candidates:
        primary = (translated_candidates[0] or "").strip()
        for zh_chunk in re.findall(r"[一-鿿]{3,}", primary):
            max_sub = min(len(zh_chunk) - 1, 6)
            for sub_len in range(max_sub, 1, -1):
                _add(2, zh_chunk[:sub_len])
                _add(2, zh_chunk[len(zh_chunk) - sub_len:])

    return tiers[0] + tiers[1] + tiers[2]


def _matches(text, term):
    # Latin terms may touch CJK characters. Keep punctuation in C++ and AT&T.
    left = r"(?<![a-z0-9_])" if re.match("[a-z0-9_]", term, re.I) else ""
    right = r"(?![a-z0-9_])" if re.search("[a-z0-9_]$", term, re.I) else ""
    return list(re.finditer(left + re.escape(term) + right, text, re.I))


def infer_aligned_target_span(
    selected_phrase: str,
    primary_candidates: list[str] | tuple[str, ...],
    google_text: str,
    target_text: str,
) -> str | None:
    """利用 Google 译文中的命中区间作为上下文锚点，反推 AI 译文中对应位置的完整词组。

    例如：
    - Google: "修剪未使用的 Pillow、pygame 和源精灵工件"
    - AI:     "清理未使用的 Pillow、pygame 和源精灵素材文件"
    - 当选中 "prune"（Google 命中 "修剪"），紧邻后缀锚点是 "未使用的"，从而在 AI 中精准定位出 "清理"；
    - 当选中 "source sprite artifacts"（Google 命中 "源精灵工件"），紧邻前缀锚点是 "和"，从而在 AI 中精准定位出 "源精灵素材文件"。
    """
    if not google_text or not target_text:
        return None

    gg_line = google_text.strip()
    tg_line = target_text.strip()
    if not gg_line or not tg_line or gg_line == tg_line:
        return None

    # 1. 在 Google 整句译文中找到当前选区对应的区间 [g_start, g_end)
    search_terms = list(primary_candidates or [])
    if selected_phrase and selected_phrase.strip() not in search_terms:
        search_terms.append(selected_phrase.strip())

    g_start = -1
    g_end = -1
    for term in search_terms:
        if not term:
            continue
        hits = _matches(gg_line, term)
        if len(hits) > 1:
            return None
        if hits:
            g_start, g_end = hits[0].span()
            break

    if g_start == -1:
        return None

    g_prefix = gg_line[:g_start]
    g_suffix = gg_line[g_end:]

    # 2. 在 target_text 中对齐左边界 t_start
    if not g_prefix:
        t_start = 0
    else:
        t_start = -1
        # 从紧邻 g_start 左侧取最长公共后缀（最多 10 个字符，至少 1 个字符）在 target_text 中定位
        for anchor_len in range(min(len(g_prefix), 10), 0, -1):
            anchor = g_prefix[-anchor_len:]
            pos = tg_line.find(anchor)
            if pos != -1 and tg_line.count(anchor) == 1:
                t_start = pos + len(anchor)
                break
        if t_start == -1:
            return None

    # 3. 在 target_text 中对齐右边界 t_end
    if not g_suffix:
        t_end = len(tg_line)
    else:
        t_end = -1
        for anchor_len in range(min(len(g_suffix), 10), 0, -1):
            anchor = g_suffix[:anchor_len]
            pos = tg_line.find(anchor, t_start)
            if pos != -1 and tg_line.count(anchor) == 1:
                t_end = pos
                break
        if t_end == -1:
            return None

    if t_end <= t_start:
        return None

    span = tg_line[t_start:t_end].strip()
    # 防止锚点过短导致误框选整句
    max_reasonable_len = max(len(gg_line[g_start:g_end]) * 3, 12)
    if not span or len(span) > max_reasonable_len:
        return None

    return span


def highlight_html_with_candidates(
    html: str,
    candidates: list[str],
    span_style: str,
    *,
    occurrence=0,
    source_count=1,
    position=.5,
    entire=False,
) -> tuple[str, bool]:
    """Match visible text only, then wrap the corresponding runs in the original markup."""
    parts = re.split(r"(<[^>]*>)", html)
    plain = "".join(unescape(part) if i % 2 == 0 else "\n" if part == "<br>" else ""
                    for i, part in enumerate(parts))
    if entire:
        start, end = 0, len(plain)
    else:
        for word in candidates:
            hits = _matches(plain, word) if word else []
            if not hits:
                continue
            if len(hits) == source_count:
                hit = hits[occurrence]
            else:
                hit = min(hits, key=lambda m: abs((m.start() + m.end()) / 2 - position * len(plain)))
            start, end = hit.span()
            break
        else:
            return html, False

    offset = 0
    for i, part in enumerate(parts):
        if i % 2:
            offset += int(part == "<br>")
            continue
        text = unescape(part)
        a, b = max(0, start - offset), min(len(text), end - offset)
        if a < b:
            parts[i] = (escape(text[:a]) + f'<span style="{span_style}">' +
                        escape(text[a:b]) + "</span>" + escape(text[b:]))
        offset += len(text)
    return "".join(parts), bool(plain)


class SelectionTranslationHelper(QObject):
    translation_ready = Signal(int, str, object)

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self._selection_generation = 0
        self._pending_selection = ""
        self._translation_cache = {}
        self._debounce_timer = QTimer(self)
        self._debounce_timer.setSingleShot(True)
        self._debounce_timer.setInterval(180)
        self._debounce_timer.timeout.connect(self._start_pending_translation)
        self.translation_ready.connect(self._apply_translation_result)

    def _is_full_input_selected(self, selected_text: str) -> bool:
        full_text = self.window.input_edit.toPlainText().strip()
        if not full_text or not selected_text:
            return False
        norm_sel = " ".join(selected_text.split())
        norm_full = " ".join(full_text.split())
        return norm_sel == norm_full

    def handle_selection_changed(self):
        self._selection_generation += 1
        self._debounce_timer.stop()
        self._pending_selection = ""
        self.reset_results()
        results = getattr(self.window, "_last_results", None)
        if not results or self.window.minimal or self.window.main_scroll.isHidden():
            return
        cursor = self.window.input_edit.textCursor()
        selected = cursor.selectedText().replace("\u2029", "\n").strip()
        if not selected:
            return
        full = self.window.input_edit.toPlainText()
        original = getattr(self.window, "_last_translated_text", "")
        if full.strip() != original.replace("\r\n", "\n").replace("\r", "\n").strip():
            return
        entire = self._is_full_input_selected(selected)
        if not entire and len(selected) > 100:
            return
        self._pending_selection = selected
        self._entire = entire
        self._target = results.get("target") or choose_google_translation_args(full)[1]
        if not entire:
            # QTextCursor offsets count UTF-16 units, including two for a non-BMP character.
            prefix = self.window.input_edit.textCursor()
            prefix.setPosition(0)
            prefix.setPosition(cursor.selectionStart(), QTextCursor.KeepAnchor)
            start = len(prefix.selectedText()) + len(cursor.selectedText()) - len(cursor.selectedText().lstrip())
            hits = _matches(full, selected)
            self._location = dict(
                occurrence=next((i for i, m in enumerate(hits) if m.start() == start), 0),
                source_count=len(hits),
                position=(start + len(selected) / 2) / max(1, len(full)),
            )
        self.refresh()
        if not entire and not results.get("ocr_only") and selected not in self._translation_cache:
            self._debounce_timer.start()

    def refresh(self):
        selected = self._pending_selection
        if selected and not self.window.minimal:
            self._apply_candidates_to_labels(selected, self._translation_cache.get(selected, ()))

    def cancel_pending(self):
        self._selection_generation += 1
        self._debounce_timer.stop()
        self._pending_selection = ""
        self._translation_cache.clear()

    def _start_pending_translation(self):
        selected_text = self._pending_selection
        current_selection = self.window.input_edit.textCursor().selectedText().replace(" ", "\n").strip()
        if not selected_text or current_selection != selected_text:
            return

        generation = self._selection_generation
        result = getattr(self.window, "_last_results", {})
        if result.get("ocr_only"):
            return
        config = None
        if not result.get("google_enabled", True):
            from core.config import load_app_config
            config = load_app_config()
        _SELECTION_LOOKUP_EXECUTOR.submit(
            self._translate_selection, generation, selected_text, self._target, config
        )

    def reset_results(self):
        if hasattr(self.window, '_base_ai_html') and self.window._base_ai_html:
            self.window.ai_result_lbl.setText(self.window._base_ai_html)
        if hasattr(self.window, '_base_google_html') and self.window._base_google_html:
            self.window.google_result_lbl.setText(self.window._base_google_html)

    def _translate_selection(self, generation, selected_text, target, config):
        try:
            if generation != self._selection_generation:
                return
            if config is not None:
                from ui.screenshot_translation import translate_texts_batched
                value = translate_texts_batched([selected_text], target, ai_config=config).get(selected_text)
                candidates = (value,) if value else ()
            else:
                candidates = google_translate_candidates(selected_text, target)
            if candidates and generation == self._selection_generation:
                self.translation_ready.emit(generation, selected_text, tuple(candidates))
        except Exception as e:
            logger.error(f"选择高亮翻译出错: {e}")

    def _span_style(self) -> str:
        palette = theme_palette(getattr(self.window, "theme", "fluent"))
        bg_color = palette["primary"]
        text_color = "#ffffff"
        return f"background-color: {bg_color}; color: {text_color};"

    def _apply_candidates_to_labels(self, source_text, translated_candidates):
        results = self.window._last_results
        terms = [] if self._entire else build_highlight_candidates(source_text, translated_candidates)
        google = results.get("google") or ""
        ai = (results.get("doubao") or "").replace("**", "")
        for key, raw, html, label in (
            ("doubao", ai, self.window._base_ai_html, self.window.ai_result_lbl),
            ("google", google, self.window._base_google_html, self.window.google_result_lbl),
        ):
            if not raw.strip() or raw.startswith("❌") or not html or results.get(key + "_error"):
                continue
            # The last div contains the translation. Leave phonetics and the stream cursor alone.
            prefix, sep, body = html.rpartition("<div>")
            body, tail, rest = body.partition("<span ")
            candidates = terms
            if key == "doubao" and translated_candidates and google and not results.get("doubao_loading"):
                aligned = infer_aligned_target_span(source_text, translated_candidates, google, ai)
                if aligned and aligned not in terms:
                    candidates = [*translated_candidates, aligned, *terms]
            marked, hit = highlight_html_with_candidates(
                body, candidates, self._span_style(), entire=self._entire,
                **({} if self._entire else self._location))
            label.setText(prefix + sep + marked + tail + rest if hit else html)

    @Slot(int, str, object)
    def _apply_translation_result(self, generation, source_text, target_candidates):
        if generation != self._selection_generation:
            return

        current_selection = self.window.input_edit.textCursor().selectedText().replace(" ", "\n").strip()
        if current_selection != source_text:
            return

        if isinstance(target_candidates, str):
            candidates_tuple = (target_candidates,)
        else:
            candidates_tuple = tuple(target_candidates or ())

        self._translation_cache[source_text] = candidates_tuple
        if len(self._translation_cache) > 64:
            self._translation_cache.pop(next(iter(self._translation_cache)))

        self._apply_candidates_to_labels(source_text, candidates_tuple)
