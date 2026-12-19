import re
import hashlib
import time
from collections import OrderedDict
import threading
from html import escape
from queue import Empty, Queue
from statistics import median

from PySide6.QtCore import QEvent, QPointF, QRect, QRectF, QTimer, Qt, Signal, Slot, QPropertyAnimation
from PySide6.QtGui import QImage, QPixmap, QColor, QCursor, QFont, QFontMetrics, QGuiApplication, QKeySequence, QPainter, QPen, QRadialGradient
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QButtonGroup, QDialog, QFrame, QGraphicsOpacityEffect, QHBoxLayout, QSizeGrip, QSizePolicy, QLabel, QProgressBar, QPushButton, QToolTip, QVBoxLayout, QWidget,
)

from core.config import load_app_config, logger
from core.ocr_regions import OcrRegion, restore_layout, merge_paragraphs
from core.translator import (
    choose_translation_target, create_ai_client, friendly_ai_error,
    google_translate_text, translate_screenshot_batch,
)
from ui.corners import CONTROL, WINDOW, PANEL, ToolDialog, RoundedMenu, continuous_path, surface, text_dialog
from ui.loading import draw_runner
from ui.theme import theme_palette, effective_theme
from ui.ui_main_window import _tool_icon

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_BATCH_MARKER_RE = re.compile(r"\[\[\s*(\d+)\s*\]\]")
_BATCH_MAX_CHARS = 2600
_AI_BATCH_MAX_CHARS = 1200
_AI_BATCH_MAX_ITEMS = 8
_ENTRY_OVERHEAD = 10
_ai_cache = OrderedDict()
_ai_cache_lock = threading.Lock()
_request_slots = threading.BoundedSemaphore(3)


def _request(cancel_event, fn, *args):
    while cancel_event is None or not cancel_event.is_set():
        if _request_slots.acquire(timeout=0.1):
            try:
                if cancel_event is None or not cancel_event.is_set():
                    return fn(*args)
            finally:
                _request_slots.release()
    raise InterruptedError()



def _region_needs_translation(text: str, target: str, *, automatic=True) -> bool:
    """过滤纯数字/纯符号，或已完全处于目标语言的文本块，避免无意义的请求与像素覆盖。"""
    cleaned = (text or "").strip()
    if not cleaned:
        return False
    if not any(c.isalpha() for c in cleaned):
        return False
    if not automatic:
        return True
    if target == "zh-CN" and all(not c.isalpha() or _CJK_RE.fullmatch(c) for c in cleaned):
        return False
    if target == "en" and cleaned.isascii():
        return False
    return True


def _untranslated_sentence(src, dst, target):
    if target in ("zh-CN", "zh-TW") and src.strip() == dst.strip():
        if re.search(r"[ぁ-ヿ가-힣]", src) or len(re.findall(r"[A-Za-zÀ-ɏ]+", src)) >= 2:
            return True
    if target != "zh-CN" or _CJK_RE.search(dst):
        return False
    return (len(re.findall(r"[A-Za-z]+", src)) >= 8 and not _CJK_RE.search(src))


def _source_script(text):
    for script, pattern in (("ja", r"[ぁ-ヿ]"), ("ko", r"[가-힣]"), ("zh", _CJK_RE),
                            ("cyrillic", r"[Ѐ-ӿ]"), ("arabic", r"[؀-ۿ]"), ("thai", r"[ก-๛]")):
        if re.search(pattern, text):
            return script
    return "other"


def _parse_indexed_batch_translation(translated_block: str, count: int) -> dict[int, str]:
    """解析带 [[1]]...[[N]] 显式锚点的批量译文，避免跨行并句或错位。"""
    matches = list(_BATCH_MARKER_RE.finditer(translated_block or ""))
    if not matches:
        return {}
    parsed: dict[int, str] = {}
    for pos, match in enumerate(matches):
        idx = int(match.group(1))
        if not (1 <= idx <= count) or idx in parsed:
            continue
        start = match.end()
        end = matches[pos + 1].start() if pos + 1 < len(matches) else len(translated_block)
        segment = translated_block[start:end].strip()
        if segment:
            parsed[idx] = " ".join(segment.splitlines()).strip()
    return parsed


def _split_ai_text(text):
    limit = _AI_BATCH_MAX_CHARS - _ENTRY_OVERHEAD
    while len(text) > limit:
        window = text[:limit]
        end = max(window.rfind(mark) for mark in ("。", "！", "？", ". ", "! ", "? ")) + 1
        if end < limit // 2:
            end = window.rfind(" ")
        if end < limit // 2:
            end = limit
        yield text[:end].strip()
        text = text[end:].lstrip()
    if text:
        yield text


def translate_texts_batched(texts: list[str], target: str, cancel_event=None, on_result=None,
                            *, ai_config=None, on_error=None, refresh=False) -> dict[str, str]:
    """按编号匹配译文，每条结果就绪时通知预览，缺失项单独补译。"""
    unique_texts: list[str] = []
    seen: set[str] = set()
    for raw in texts:
        single_line = " ".join((raw or "").splitlines()).strip()
        if single_line and single_line not in seen:
            seen.add(single_line)
            unique_texts.append(single_line)

    if not unique_texts:
        return {}

    if cancel_event is not None and cancel_event.is_set():
        return {}
    results = {}
    parts_by_source = {}
    sources_by_part = {}
    if ai_config is not None:
        from openai import APITimeoutError
        client = create_ai_client(ai_config)
        model = ai_config.get("DOUBAO_MODEL_EP", "").strip()
        if not client or not model:
            if on_error:
                on_error("请在设置中填写 AI 密钥和模型名称")
            if on_result:
                for src in unique_texts:
                    on_result(src, "")
            return dict.fromkeys(unique_texts, "")

        scope = (model, ai_config.get("AI_BASE_URL"), target,
                 hashlib.sha256(ai_config.get("DOUBAO_API_KEY", "").encode()).digest())
        with _ai_cache_lock:
            for text in unique_texts:
                key = (scope, text)
                if not refresh and key in _ai_cache:
                    results[text] = _ai_cache[key]
                    _ai_cache.move_to_end(key)
        if on_result:
            for text, value in results.items():
                on_result(text, value)
        unique_texts = [text for text in unique_texts if text not in results]
        for src in unique_texts:
            parts = list(_split_ai_text(src))
            parts_by_source[src] = parts
            for part in dict.fromkeys(parts):
                sources_by_part.setdefault(part, []).append(src)
        unique_texts = list(sources_by_part)
    max_items = _AI_BATCH_MAX_ITEMS if ai_config is not None else 20
    # Google infers one source language for the entire numbered batch.
    previous_script = None
    max_chars = _AI_BATCH_MAX_CHARS if ai_config is not None else _BATCH_MAX_CHARS
    batches: list[list[str]] = []
    current_batch: list[str] = []
    current_len = 0
    for item in unique_texts:
        script = _source_script(item) if ai_config is None else None
        entry_len = len(item) + _ENTRY_OVERHEAD
        if current_batch and (script != previous_script or len(current_batch) >= max_items
                              or current_len + entry_len > max_chars):
            batches.append(current_batch)
            current_batch = []
            current_len = 0
        current_batch.append(item)
        previous_script = script
        current_len += entry_len
    if current_batch:
        batches.append(current_batch)

    pending = Queue()
    retries = Queue()
    for batch in batches:
        pending.put(batch)
    lock = threading.Lock()

    def cancelled():
        return cancel_event is not None and cancel_event.is_set()

    def publish(src, dst):
        if cancelled():
            return
        if _untranslated_sentence(src, dst, target):
            dst = ""
        if ai_config is not None and dst:
            with _ai_cache_lock:
                _ai_cache[scope, src] = dst
                if len(_ai_cache) > 256:
                    _ai_cache.popitem(last=False)
        with lock:
            results[src] = dst
        if on_result is not None:
            on_result(src, dst)

    translated_parts = {}

    def publish_part(part, value):
        if _untranslated_sentence(part, value, target):
            value = ""
        ready = []
        with lock:
            translated_parts[part] = value
            for src in sources_by_part[part]:
                parts = parts_by_source[src]
                if all(p in translated_parts for p in parts):
                    values = [translated_parts[p] for p in parts]
                    ready.append((src, " ".join(values) if all(values) else ""))
        for src, dst in ready:
            publish(src, dst)

    def worker(queue, retrying):
        while not cancelled():
            try:
                batch = queue.get_nowait()
            except Empty:
                return
            if ai_config is not None:
                try:
                    parsed = _request(cancel_event, translate_screenshot_batch, client, model, batch, target)
                    if not parsed:
                        raise ValueError("No indexed translations")
                except Exception as error:
                    if cancelled():
                        return
                    if not retrying and isinstance(error, (APITimeoutError, TimeoutError)):
                        midpoint = max(1, len(batch) // 2)
                        retries.put(batch[:midpoint])
                        if midpoint < len(batch):
                            retries.put(batch[midpoint:])
                        logger.warning("AI 截图翻译超时，重试本批 %d 条", len(batch))
                        continue
                    logger.warning("AI 截图翻译失败: %s", type(error).__name__)
                    if on_error:
                        on_error("AI 返回格式异常" if isinstance(error, ValueError) else friendly_ai_error(error))
                    for src in batch:
                        publish_part(src, "")
                    continue
                for i, src in enumerate(batch, 1):
                    needs_retry = i not in parsed or _untranslated_sentence(src, parsed[i], target)
                    if not retrying and len(batch) > 1 and needs_retry:
                        retries.put([src])
                    else:
                        publish_part(src, parsed.get(i, ""))
                continue
            if len(batch) == 1:
                src = batch[0]
                try:
                    dst = _request(cancel_event, google_translate_text, src, target).strip()
                except Exception as error:
                    logger.warning("截图原位翻译失败: %s", type(error).__name__)
                    dst = ""
                publish(src, dst)
                continue

            joined = "\n".join(f"[[{i}]] {src}" for i, src in enumerate(batch, start=1))
            try:
                parsed = _parse_indexed_batch_translation(_request(cancel_event, google_translate_text, joined, target), len(batch))
            except Exception as error:
                logger.warning("截图批量请求失败: %s", type(error).__name__)
                for src in batch:
                    publish(src, "")
                continue
            for i, src in enumerate(batch, start=1):
                if cancelled():
                    return
                if i in parsed and not _untranslated_sentence(src, parsed[i], target):
                    publish(src, parsed[i])
                else:
                    retries.put([src])

    # 共用最多三个请求槽位。单批正常返回时无需再创建线程。
    def run_pending(queue, retrying=False):
        helpers = [threading.Thread(target=worker, args=(queue, retrying), daemon=True)
                   for _ in range(min(2, max(0, queue.qsize() - 1)))]
        for helper in helpers:
            helper.start()
        worker(queue, retrying)
        for helper in helpers:
            helper.join()

    run_pending(pending)
    if not retries.empty() and not cancelled():
        run_pending(retries, retrying=True)
    return results


def _repair_patch(original, rect):
    import cv2
    import numpy as np
    from ui.snipping_widget import qimage_to_bgr_array
    area = rect.adjusted(-5, -5, 5, 5).intersected(original.rect())
    if area.width() * area.height() > 500000:
        return None
    pixels = qimage_to_bgr_array(original.copy(area))
    gray = cv2.cvtColor(pixels, cv2.COLOR_BGR2GRAY)
    edges = cv2.Canny(gray, 55, 130)
    mask = cv2.dilate(edges, np.ones((5, 5), np.uint8))
    if not mask.any():
        return None
    repaired = cv2.inpaint(pixels, mask, 3, cv2.INPAINT_TELEA)
    return QImage(repaired.data, area.width(), area.height(), repaired.strides[0],
                  QImage.Format_BGR888).copy(rect.translated(-area.topLeft()))


def list_font_sizes(regions):
    """Use the median line height for runs of aligned, regularly spaced labels."""
    groups = []
    rows = []
    spacing = None
    for index, region in enumerate(regions):
        x, y, width, height = region.bounds
        if height <= 0 or width > 16 * height or "\n" in region.text:
            groups.append(rows)
            rows = []
            spacing = None
            continue
        center = y + height / 2
        if rows:
            gap = center - rows[-1][1]
            previous = rows[-1][2]
            if (abs(x - rows[0][0]) > max(4, height * .4)
                    or not 1.1 * max(height, previous) <= gap <= 3 * min(height, previous)
                    or max(height, previous) > 1.5 * min(height, previous)
                    or (spacing and abs(gap - spacing) > spacing * .25)):
                groups.append(rows)
                rows = []
                spacing = None
            elif spacing is None:
                spacing = gap
        rows.append((x, center, height, index))
    groups.append(rows)
    result = {}
    for group in groups:
        if len(group) < 3:
            continue
        line_height = median(row[2] for row in group)
        row_pitch = min(b[1] - a[1] for a, b in zip(group, group[1:]))
        # Reserve space between rows for ascenders and descenders.
        size = max(8, min(96, round(row_pitch * .67), max(17, round(line_height * 1.05))))
        for _, _, _, index in group:
            result[index] = size
    return result


def article_layout(regions, results, original):
    """Fit one font across aligned body text, reflowing wrapped lines as paragraphs."""
    if original is None or len(regions) < 2:
        return {}
    rects = [QRect(*region.bounds) for region in regions]
    height = median(rect.height() for rect in rects)
    if height < 6 or sum(rect.width() > height * 16 for rect in rects) < 2:
        return {}
    # Group only single-column text. Avoid drawing across neighbouring controls.
    left = min(rect.left() for rect in rects)
    if any(rect.left() - left > height or rect.height() < height * .6 for rect in rects):
        return {}
    if any(a.bottom() >= b.top() for a, b in zip(rects, rects[1:])):
        return {}
    groups = []
    for index, rect in enumerate(rects):
        if index not in results:
            continue
        if (groups and groups[-1][-1] == index - 1
                and rect.top() - rects[index - 1].bottom() <= height * .65):
            groups[-1].append(index)
        else:
            groups.append([index])
    if not groups:
        return {}

    blocks = []
    for group in groups:
        first, last = group[0], group[-1]
        area = QRect(rects[first])
        for index in group[1:]:
            area = area.united(rects[index])
        above = rects[first - 1].bottom() + 1 if first else 0
        below = rects[last + 1].top() if last + 1 < len(rects) else original.height()
        pad = min(round(height * .35), (area.top() - above) // 2, (below - area.bottom() - 1) // 2)
        area.adjust(0, -pad, 0, pad)
        text = " ".join(results[i] for i in group)
        blocks.append((group, area, text))

    font = QFont("Microsoft YaHei")
    flags = int(Qt.AlignLeft | Qt.AlignVCenter | Qt.TextWordWrap | Qt.TextWrapAnywhere)
    for size in range(min(96, max(17, round(height * .95))), 7, -1):
        font.setPixelSize(size)
        metrics = QFontMetrics(font, original)
        if all(metrics.boundingRect(area.adjusted(1, 0, -1, 0), flags, text).height() <= area.height()
               for _, area, text in blocks):
            return {group[0]: (group, area, text, size) for group, area, text in blocks}
    return {}


def _label_rect(original, rect, metrics, text, background):
    """Extend into blank pixels only. Leave icons, neighbouring text and dividers intact."""
    import numpy as np

    extra = max(0, metrics.height() - rect.height())
    target = rect.adjusted(0, -extra // 2, 0, extra // 2)
    target.setWidth(max(rect.width(), metrics.horizontalAdvance(text) + 3))
    target = target.intersected(original.rect())
    if target.isEmpty() or target == rect:
        return target
    sample_offset = target.top()
    sample = original.copy(target).convertToFormat(QImage.Format_RGBA8888)
    rgb = np.frombuffer(sample.constBits(), dtype=np.uint8).reshape(target.height(), target.width(), 4)[:, :, :3]
    base = np.array(background.getRgb()[:3], dtype=np.int16)
    occupied = (np.abs(rgb - base) > 20).any(axis=2)
    if occupied[:rect.top() - target.top(), :rect.width()].any():
        target.setTop(rect.top())
    if occupied[rect.bottom() + 1 - sample_offset:, :rect.width()].any():
        target.setBottom(rect.bottom())
    obstacles = np.flatnonzero(occupied[:, rect.width():].any(axis=0))
    if obstacles.size:
        target.setWidth(rect.width() + max(0, int(obstacles[0]) - 1))
    return target


def draw_translation(image, original, bounds, text, repair=False, label_size=None, *, article=None):
    rect = QRect(*bounds)
    margin = max(1, rect.height() // 8)
    outside = rect.adjusted(-margin, -margin, margin, margin).intersected(original.rect())
    xs = (outside.left(), outside.center().x(), outside.right())
    ys = (outside.top(), outside.center().y(), outside.bottom())
    samples = [
        original.pixelColor(x, y)
        for x in xs for y in ys
        if not rect.contains(x, y)
    ]
    background = QColor(245, 245, 245)
    if samples:
        background = QColor(*(round(median(c.getRgb()[i] for c in samples)) for i in range(3)))
    brightness = (299 * background.red() + 587 * background.green() + 114 * background.blue()) / 1000
    foreground = QColor("#161A20") if brightness >= 145 else QColor("#FFFFFF")
    patch = None
    if repair:
        try:
            patch = _repair_patch(original, rect)
        except Exception as exc:
            logger.warning("背景修复失败: %s", type(exc).__name__)
    painter = QPainter(image)
    try:
        if patch is None:
            painter.fillRect(rect, background)
        else:
            painter.drawImage(rect, patch)
        painter.setPen(foreground)
        painter.setRenderHint(QPainter.TextAntialiasing)
        font = QFont("Microsoft YaHei")
        if article is not None:
            area, size = article
            font.setPixelSize(size)
            painter.setFont(font)
            painter.setClipRect(area)
            flags = int(Qt.AlignLeft | Qt.AlignVCenter | Qt.TextWordWrap | Qt.TextWrapAnywhere)
            painter.drawText(area.adjusted(1, 0, -1, 0), flags, text)
            return area
        area = rect
        if "\n" not in text and (label_size or rect.height() <= 26):
            font.setPixelSize(label_size or max(17, rect.height()))
            painter.setFont(font)
            metrics = painter.fontMetrics()
            area = _label_rect(original, rect, metrics, text, background)
            if area.height() >= metrics.height() and (label_size or metrics.horizontalAdvance(text) <= area.width() - 2):
                painter.setClipRect(area)
                label = metrics.elidedText(text, Qt.ElideRight, max(0, area.width() - 2))
                painter.drawText(area.adjusted(1, 0, -1, 0), int(Qt.AlignLeft | Qt.AlignVCenter), label)
                return area
        painter.setClipRect(area)
        text_rect = QRectF(area.adjusted(1, 0, -1, 0))
        flags = int(Qt.AlignLeft | Qt.AlignVCenter | Qt.TextWrapAnywhere)
        largest = min(label_size or 96, max(8, area.height()))
        smallest = min(15, largest)
        # Tight crops can have less vertical space than a normal line of text.
        font.setPixelSize(smallest)
        while smallest > 8 and QFontMetrics(font).height() > area.height():
            smallest -= 1
            font.setPixelSize(smallest)
        for size in range(largest, smallest - 1, -1):
            font.setPixelSize(size)
            painter.setFont(font)
            if painter.boundingRect(text_rect, flags, text).height() <= area.height():
                painter.drawText(text_rect, flags, text)
                break
        else:
            label = QFontMetrics(font).elidedText(text, Qt.ElideRight, max(0, int(text_rect.width())))
            painter.drawText(text_rect, int(Qt.AlignLeft | Qt.AlignVCenter), label)
    finally:
        painter.end()
    return area


class ScreenshotCanvas(QWidget):
    zoom_changed = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.original = None
        self.translated = None
        self.regions = ()
        self.label_sizes = {}
        self.drawn_rects = {}
        self.results = {}
        self.show_original = False
        self.overlay_text = ""
        self.ai_waiting = False
        self.overlay_is_error = False
        self.loading = False
        self.started_at = 0.
        self.progress = None
        self.setMinimumHeight(160)
        self.reset_zoom()

    def region_rect(self, index):
        return self.drawn_rects.get(index, QRect(*self.regions[index].bounds))

    def reflow_article(self, repair):
        layout = article_layout(self.regions, self.results, self.original)
        if not layout:
            return False
        self.translated = self.original.copy()
        self.drawn_rects.clear()
        for group, area, text, size in layout.values():
            for index in group:
                bounds = self.regions[index].bounds
                if index != group[0]:
                    draw_translation(self.translated, self.original, bounds, "", repair)
                line = QRect(*bounds)
                line.setLeft(area.left())
                line.setRight(area.right())
                self.drawn_rects[index] = line
            draw_translation(self.translated, self.original, self.regions[group[0]].bounds,
                             text, repair, article=(area, size))
        self.update()
        return True

    def reset_zoom(self):
        self._zoom = 1.0
        self._offset = QPointF()
        self._drag = None
        self.unsetCursor()
        self.zoom_changed.emit(100)
        self.update()

    def wheelEvent(self, event):
        if self.original is None or not event.angleDelta().y():
            return
        before = self._image_rect()
        anchor = event.position()
        self._zoom = min(8.0, max(1.0, self._zoom * 1.2 ** (event.angleDelta().y() / 120)))
        after = self._image_rect()
        self._offset += anchor - after.center() - (anchor - before.center()) * (after.width() / before.width())
        self.setCursor(Qt.OpenHandCursor if self._zoom > 1 else Qt.ArrowCursor)
        self.zoom_changed.emit(round(self._zoom * 100))
        self.update()
        event.accept()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self._zoom > 1:
            self._drag = event.position()
            self.setCursor(Qt.ClosedHandCursor)

    def mouseMoveEvent(self, event):
        if self._drag is not None:
            self._offset += event.position() - self._drag
            self._drag = event.position()
            self.update()

    def mouseReleaseEvent(self, event):
        if self._drag is not None:
            self._drag = None
            self.setCursor(Qt.OpenHandCursor if self._zoom > 1 else Qt.ArrowCursor)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.reset_zoom()


    def _image_rect(self):
        scale = min(max(1, self.width() - 22) / self.original.width(), max(1, self.height() - 22) / self.original.height(), 2)
        scale *= self._zoom
        width, height = self.original.width() * scale, self.original.height() * scale
        dx, dy = max(0, (width - self.width()) / 2), max(0, (height - self.height()) / 2)
        self._offset = QPointF(max(-dx, min(dx, self._offset.x())), max(-dy, min(dy, self._offset.y())))
        return QRectF((self.width() - width) / 2, (self.height() - height) / 2, width, height).translated(self._offset)

    def _wait_rect(self):
        rect = QRectF(0, 0, min(260, self.width() - 12), 88)
        rect.moveCenter(QRectF(self.rect()).center())
        return rect

    def _draw_wait(self, painter):
        box = self._wait_rect()
        painter.translate(box.topLeft())
        w = box.width()
        draw_runner(painter, QRectF((w - 96) / 2, 0, 96, 40), Qt.white)
        title = "正在识别文字" if self.progress is None else ("AI 正在翻译" if self.ai_waiting else "正在翻译")
        font = QFont("Microsoft YaHei UI")
        font.setPixelSize(14)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(Qt.white)
        painter.drawText(QRectF(0, 42, w, 22), Qt.AlignCenter, title)
        seconds = int(time.monotonic() - self.started_at)
        detail = f"已用 {seconds} 秒"
        if self.progress is not None:
            done, total = self.progress
            detail = f"已处理 {done}/{total} 处   ·   " + detail
        font.setPixelSize(12)
        font.setBold(False)
        painter.setFont(font)
        painter.setPen(QColor(255, 255, 255, 220))
        painter.drawText(QRectF(0, 63, w, 22), Qt.AlignCenter, detail)

    def paintEvent(self, event):
        if self.original is None:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        image = self.original if self.show_original else self.translated
        img_rect = self._image_rect()
        painter.drawImage(img_rect, image, QRectF(image.rect()))

        if self.loading and not self.show_original:
            mask = QRadialGradient(QRectF(self.rect()).center(), 210)
            mask.setColorAt(0, QColor(9, 14, 24, 228))
            mask.setColorAt(.45, QColor(9, 14, 24, 212))
            mask.setColorAt(1, QColor(9, 14, 24, 145))
            painter.fillRect(self.rect(), mask)
            self._draw_wait(painter)
        elif self.overlay_is_error and self.overlay_text:
            font = QFont("Microsoft YaHei UI", 10)
            font.setBold(True)
            painter.setFont(font)
            fm = painter.fontMetrics()
            text_w = fm.horizontalAdvance(self.overlay_text)
            pill_w = min(self.width() - 24, text_w + 42)
            pill_h = 34
            pill_x = (self.width() - pill_w) / 2
            pill_y = max(12.0, min(img_rect.bottom() - pill_h - 14, self.height() - pill_h - 14))
            pill_rect = QRectF(pill_x, pill_y, pill_w, pill_h)

            bg_color = QColor(127, 29, 29, 224)
            border_color = QColor(248, 113, 113, 180)
            painter.setBrush(bg_color)
            painter.setPen(QPen(border_color, 1))
            painter.drawPath(continuous_path(pill_rect, 17))

            dot_color = QColor(248, 113, 113, 235)
            painter.setPen(Qt.NoPen)
            painter.setBrush(dot_color)
            painter.drawEllipse(QRectF(pill_rect.left() + 14, pill_rect.center().y() - 4, 8, 8))

            painter.setPen(QColor("#F8FAFC"))
            label_rect = QRectF(pill_rect.left() + 28, pill_rect.top(), pill_rect.width() - 38, pill_rect.height())
            elided = fm.elidedText(self.overlay_text, Qt.ElideRight, max(20, int(label_rect.width())))
            painter.drawText(label_rect, int(Qt.AlignLeft | Qt.AlignVCenter), elided)

        painter.end()

    def event(self, event):
        if event.type() == QEvent.Type.ToolTip and self.original is not None:
            display = self._image_rect()
            if not self.show_original and display.contains(event.pos()):
                x = (event.pos().x() - display.x()) * self.original.width() / display.width()
                y = (event.pos().y() - display.y()) * self.original.height() / display.height()
                for index, result in self.results.items():
                    if QRectF(self.region_rect(index)).contains(x, y):
                        src = self.regions[index].text
                        tip_html = (
                            f"<qt><b>译文：</b>{escape(result)}<br>"
                            f"<span style='color:#888;'>原文：{escape(src)}</span></qt>"
                        )
                        QToolTip.showText(event.globalPos(), tip_html, self)
                        return True
            QToolTip.hideText()
            event.ignore()
            return True
        return super().event(event)


class PinnedImageWindow(ToolDialog):
    def __init__(self, image, initial_size):
        super().__init__(None, Qt.Window | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle("ManboShot · 已固定")
        self.image = image.copy()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 10, 16, 14)
        self.add_header(layout, theme_palette(effective_theme(load_app_config())))
        self.image_area = QWidget(self)
        self.image_area.setMinimumSize(120, 48)
        self.image_area.setAttribute(Qt.WA_TransparentForMouseEvents)
        layout.addWidget(self.image_area, 1)
        self.initial_size = initial_size.expandedTo(self.minimumSizeHint())
        self.resize(self.initial_size)

    def paintEvent(self, event):
        area = self.image_area.geometry()
        target = QRect(self.image.rect())
        target.setSize(self.image.size().scaled(area.size(), Qt.KeepAspectRatio))
        target.moveCenter(area.center())
        painter = QPainter(self)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.drawImage(target, self.image)

    def _resize_at(self, size, anchor):
        screen = QGuiApplication.screenAt(self.mapToGlobal(anchor.toPoint())) or self.screen()
        bounds = screen.availableGeometry()
        size = size.boundedTo(bounds.size()).expandedTo(self.minimumSizeHint())
        offset = QPointF(anchor.x() * (1 - size.width() / self.width()),
                         anchor.y() * (1 - size.height() / self.height()))
        pos = self.pos() + offset.toPoint()
        pos.setX(max(bounds.left(), min(pos.x(), bounds.right() + 1 - size.width())))
        pos.setY(max(bounds.top(), min(pos.y(), bounds.bottom() + 1 - size.height())))
        self.setGeometry(QRect(pos, size))

    def wheelEvent(self, event):
        delta = event.angleDelta().y()
        if not delta:
            event.ignore()
            return
        factor = 1.2 ** (delta / 120)
        self._resize_at(self.size() * factor, event.position())
        event.accept()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._resize_at(self.initial_size, event.position())
        else:
            super().mouseDoubleClickEvent(event)


class ScreenshotTranslationDialog(QDialog):
    full_translation_requested = Signal(str, dict)
    full_translation_finished = Signal(dict)
    retry_snipping_requested = Signal()
    _region_ready = Signal(int, int, str)
    _engine_error = Signal(int, str)

    def __init__(self):
        super().__init__()
        from ui.brand import app_icon
        self.setWindowIcon(app_icon())
        self.setWindowTitle("截图原位翻译 · ManboShot")
        self.setFont(QFont("Microsoft YaHei UI"))
        self.setWindowFlags(self.windowFlags() | Qt.WindowStaysOnTopHint | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setMinimumSize(550, 250)
        self._job = 0
        self._capture_id = 0
        self._in_full_view = False
        self._use_ai = False
        self._error_message = ""
        self._completed_regions = set()
        self._pending_regions = {}
        self._failed_regions = set()
        self._source_text = ""
        self._cancel = threading.Event()
        self._region_ready.connect(self._apply_result)
        self._engine_error.connect(self._record_engine_error)
        self.finished.connect(self._release_capture)

        self._pulse_timer = QTimer(self)
        self._pulse_timer.setInterval(40)
        self._pulse_timer.timeout.connect(self._tick_pulse)

        self.canvas = ScreenshotCanvas(self)
        self.status = QLabel()
        self._base_status_text = ""
        self.canvas.zoom_changed.connect(self._refresh_status)
        self._icon_color = "#526479"
        self.retry_button = QPushButton("重新截图")
        self.retry_button.clicked.connect(self._retry_failed)
        self.retry_button.hide()
        self.original_button = QPushButton("原图")
        self.translated_button = QPushButton("译图")
        self.original_button.setCheckable(True)
        self.translated_button.setCheckable(True)
        self.translated_button.setChecked(True)
        self.original_button.toggled.connect(self._toggle_original)
        self.views = QButtonGroup(self)
        self.views.addButton(self.original_button)
        self.views.addButton(self.translated_button)
        self.copy_button = QPushButton("复制图片")
        self.copy_button.clicked.connect(self._copy_image)
        self.full_button = QPushButton("完整翻译")
        self.full_button.setObjectName("fullTranslation")
        self.full_button.clicked.connect(self._open_full)
        self.close_button = QPushButton()
        self.close_button.setObjectName("closePreview")
        self.close_button.clicked.connect(self.close)
        self.max_button = QPushButton()
        self.max_button.clicked.connect(self._toggle_size)
        self.min_button = QPushButton()
        self.min_button.clicked.connect(self.showMinimized)
        self._saved_results = {}
        self._target = None
        self._automatic = True
        self._engine = "google"
        self._pins = set()
        self._started_at = time.monotonic()
        self._repair = False
        self.engine_label = QPushButton("截图翻译")
        self.engine_menu = RoundedMenu(self)
        for name, key in (("Google 翻译", "google"), ("AI 翻译", "ai"), ("仅识别文字", "ocr")):
            self.engine_menu.addAction(name, lambda checked=False, value=key: self._switch_engine(value))
        self.engine_label.setMenu(self.engine_menu)
        self.engine_label.setToolTip("切换当前截图的翻译引擎")
        self.more = QPushButton("更多")
        self.more.setObjectName("moreTools")
        self.tools_menu = RoundedMenu(self)
        self.more.setMenu(self.tools_menu)
        self.copy_source = self.tools_menu.addAction("复制原文", lambda: QApplication.clipboard().setText(self._source_text))
        self.copy_target = self.tools_menu.addAction("复制译文", self._copy_translation)
        self.bilingual = self.tools_menu.addAction("双语对照", self._compare)
        self.tools_menu.addSeparator()
        self.tools_menu.addAction("保存当前图片…", self._save_image)
        self.tools_menu.addAction("钉住当前图片", self._pin)
        self.tools_menu.addAction("恢复缩放", self.canvas.reset_zoom)
        self.retry_failed_action = self.tools_menu.addAction("仅重试未译区域", self._retry_failed)
        self.tools_menu.addAction("重新截图", self._retry_snipping)
        self.canvas.setContextMenuPolicy(Qt.CustomContextMenu)
        self.canvas.customContextMenuRequested.connect(self._region_menu)
        self.tools_menu.aboutToShow.connect(self._refresh_tools)
        self.engine_label.setObjectName("engine")
        self.status.setObjectName("captureStatus")
        self.status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.header = QFrame()
        self.header.setObjectName("captureHeader")
        self.header.installEventFilter(self)
        self.header.setFixedHeight(60)
        toolbar = QHBoxLayout(self.header)
        toolbar.setContentsMargins(16, 0, 10, 0)
        toolbar.setSpacing(6)
        info = QVBoxLayout()
        info.setSpacing(1)
        info.setContentsMargins(0, 9, 0, 9)
        self.status.setAttribute(Qt.WA_TransparentForMouseEvents)
        info.addWidget(self.engine_label, 0, Qt.AlignLeft)
        info.addWidget(self.status)
        toolbar.addLayout(info, 1)
        self.switch = QFrame()
        self.switch.setObjectName("viewSwitch")
        self.switch.setFixedHeight(34)
        switch_layout = QHBoxLayout(self.switch)
        switch_layout.setContentsMargins(3, 3, 3, 3)
        switch_layout.setSpacing(0)
        for button in (self.translated_button, self.original_button):
            button.setFixedSize(54, 28)
            button.setToolTip("空格键切换原图和译图")
            switch_layout.addWidget(button)
        toolbar.addWidget(self.switch)
        toolbar.addWidget(self.retry_button)
        toolbar.addSpacing(4)
        self.copy_button.setToolTip("复制当前图片 (Ctrl+C)")
        self.full_button.setToolTip("打开完整翻译")
        toolbar.addWidget(self.more)
        toolbar.addWidget(self.copy_button)
        toolbar.addWidget(self.full_button)
        divider = QFrame()
        divider.setObjectName("windowDivider")
        divider.setFixedSize(1, 18)
        toolbar.addWidget(divider)
        for button, title in ((self.min_button, "最小化"), (self.max_button, "最大化"), (self.close_button, "关闭")):
            button.setFixedSize(28, 30)
            button.setToolTip(title)
            toolbar.addWidget(button)
        for button in self.header.findChildren(QPushButton):
            button.setAutoDefault(False)
            button.setFocusPolicy(Qt.NoFocus)
            button.setCursor(Qt.PointingHandCursor)

        self.loading_bar = QProgressBar()
        self.loading_bar.setTextVisible(False)
        self.loading_bar.setFixedHeight(3)
        self.loading_bar.hide()
        self.shell = QFrame()
        self.shell.setObjectName("previewShell")
        content = QVBoxLayout(self.shell)
        content.setContentsMargins(1, 1, 1, 1)
        content.setSpacing(0)
        content.addWidget(self.header)
        content.addWidget(self.loading_bar)
        content.addWidget(self.canvas, 1)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self.shell)
        self.minimal = False
        self.header_opacity = QGraphicsOpacityEffect(self.header)
        self.header_opacity.setOpacity(1)
        self.header.setGraphicsEffect(self.header_opacity)
        self.header_fade = QPropertyAnimation(self.header_opacity, b"opacity", self)
        self.header_fade.setDuration(145)
        self.header_timer = QTimer(self, singleShot=True, interval=250)
        self.header_timer.timeout.connect(self._refresh_header)
        for menu in (self.engine_menu, self.tools_menu):
            menu.aboutToHide.connect(self.header_timer.start)
        self.grip = QSizeGrip(self)
        self.grip.setFixedSize(15, 15)
        self.grip.setStyleSheet("background: transparent; image: none; border: none;")

    def _refresh_header(self):
        self.header_timer.stop()
        visible = (not self.minimal or self.underMouse() or self.engine_menu.isVisible()
                   or self.tools_menu.isVisible() or not self.retry_button.isHidden()
                   or self._failed_count or not self.loading_bar.isHidden()
                   or self.canvas.show_original or self.isMaximized())
        self.header_fade.stop()
        self.header_fade.setStartValue(self.header_opacity.opacity())
        self.header_fade.setEndValue(1. if visible else 0.)
        self.header_fade.start()

    def enterEvent(self, event):
        super().enterEvent(event)
        if self.minimal:
            self.header_timer.stop()
            self._refresh_header()

    def leaveEvent(self, event):
        super().leaveEvent(event)
        if self.minimal:
            self.header_timer.start()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "grip"):
            self._refresh_status()
            self.grip.move(self.width() - 17, self.height() - 17)
            compact = self.width() < 570
            self.copy_button.setText("复制" if compact else "复制图片")
            self.full_button.setText("全文" if compact else "完整翻译")
            for button in (self.translated_button, self.original_button):
                button.setFixedWidth(44 if compact else 54)

    def _toggle_size(self):
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.WindowStateChange and hasattr(self, "max_button"):
            self._refresh_size_icon()

    def _refresh_size_icon(self):
        maximized = self.isMaximized()
        name = "还原" if maximized else "最大化"
        self.max_button.setToolTip(name)
        _tool_icon(self.max_button, "\ue923" if maximized else "\ue922", name, self._icon_color)

    def eventFilter(self, obj, event):
        if obj is getattr(self, "header", None):
            if event.type() == QEvent.MouseButtonDblClick and event.button() == Qt.LeftButton:
                self._toggle_size()
                return True
            if event.type() == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
                return self.windowHandle().startSystemMove()
        return super().eventFilter(obj, event)

    def _tick_pulse(self):
        if not self.canvas.show_original and self.canvas.isVisible():
            self.canvas.update(self.canvas._wait_rect().toAlignedRect())

    def _set_loading_visual(self, active: bool, overlay_text: str = "", is_error: bool = False, *, ai=False):
        self.canvas.ai_waiting = active and ai
        self.canvas.loading = active
        self.canvas.started_at = self._started_at
        self.canvas.progress = None
        self.canvas.overlay_text = overlay_text
        self.canvas.overlay_is_error = is_error
        if active:
            self.loading_bar.setRange(0, 0)
            self.loading_bar.show()
            if not self._pulse_timer.isActive():
                self._pulse_timer.start()
        else:
            self._pulse_timer.stop()
            self.loading_bar.hide()
        self.canvas.update()

    def _set_status_text(self, text: str):
        self._base_status_text = text
        if self.minimal:
            self.header_timer.start()
        if text == "翻译完成":
            self.status.setToolTip(f"翻译耗时 {time.monotonic()-self._started_at:.2f} 秒")
        else:
            self.status.setToolTip(text)
        self.header.setToolTip(self.status.toolTip() + "\n滚轮缩放，拖动查看，双击图片复位")
        self._refresh_status()

    def _refresh_status(self):
        text = self._base_status_text
        if self.canvas.show_original and not self.loading_bar.isVisible():
            text = f"{text} · 当前显示原图" if self.width() >= 570 else "当前显示原图"
        if self.canvas._zoom > 1:
            text = f"{self.canvas._zoom:.0%} · 双击复位"
        self.status.setText(text)


    def _apply_dialog_theme_and_geometry(self, image):
        config = load_app_config()
        palette = theme_palette(effective_theme(config))
        minimal = config.get("DISPLAY_MODE") == "minimal" and config.get("MINIMAL_HOVER", True)
        if self.minimal != minimal:
            self.minimal = minimal
            # Reserve a transparent band so showing tools never shifts the image.
            layout = self.layout() if minimal else self.shell.layout()
            layout.insertWidget(0, self.header)
            self.header.show()
        self.header_fade.stop()
        self.header_opacity.setOpacity(1)
        self._icon_color = palette["muted"]
        _tool_icon(self.close_button, "\ue8bb", "关闭", self._icon_color)
        _tool_icon(self.min_button, "\ue921", "最小化", self._icon_color)
        self._refresh_size_icon()
        surface(self.shell, palette["window_bg"], WINDOW, palette["border"])
        surface(self.header, palette["surface"], WINDOW - 1, top_only=not self.minimal)
        surface(self.switch, palette["active"], CONTROL)
        for button in self.header.findChildren(QPushButton):
            if button in (self.translated_button, self.original_button):
                surface(button, None, CONTROL - 3, checked=palette["surface"])
            elif button is self.full_button:
                surface(button, palette["primary"], hover=palette["primary_hover"],
                        pressed=palette["primary_pressed"], disabled=palette["active"])
            else:
                surface(button, None, hover=palette["active"])
        self.setStyleSheet(f"""
            QFrame#previewShell, QFrame#captureHeader, QFrame#viewSwitch {{
                background: transparent; border: none; }}
            QFrame#captureHeader {{ border-bottom: 1px solid {palette['border']}; }}
            QFrame#windowDivider {{ background: {palette['border']}; border: none; }}
            QPushButton#engine {{ padding: 0 15px 0 0; color: {palette['text']}; font-size: 14px; font-weight: 700; }}
            QPushButton#moreTools {{ padding-right: 18px; }}
            QPushButton::menu-indicator {{ subcontrol-position: right center; }}
            QLabel#captureStatus {{ color: {palette['muted']}; font-size: 12px; }}
            QPushButton {{ background: transparent; color: {palette['text']}; border: none;
                padding: 8px 10px; font-size: 13px; }}
            QFrame#viewSwitch QPushButton {{ color: {palette['muted']}; padding: 0; }}
            QFrame#viewSwitch QPushButton:checked {{
                color: {palette['ai_accent']}; font-weight: 600; }}
            QPushButton#fullTranslation:enabled {{ color: white; font-weight: 600; }}
            QPushButton:disabled {{ color: {palette['muted']}; }}
            QProgressBar {{ background: {palette['border']}; border: none; }}
            QProgressBar::chunk {{ background: {palette['primary']}; }}
        """)
        for button in (self.min_button, self.max_button, self.close_button):
            button.setStyleSheet("padding: 0px;")
        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        if screen:
            available = screen.availableGeometry()
            width = min(max(650, round(image.width() * 1.25) + 24), round(available.width() * 0.9))
            height = min(max(270, round(image.height() * 1.25) + 88), round(available.height() * 0.85))
            self.resize(width, height)
            self.move(available.center() - self.rect().center())

    def begin_capture(self, capture_id: int, image):
        """截图框选松手后立即打开结果窗，在窗内原位展示 OCR 识别加载状态（不再额外闪出独立加载小窗）。"""
        self._cancel_job()
        self._cancel = threading.Event()
        self._saved_results.clear()
        self._target = None
        self._started_at = time.monotonic()
        self.engine_label.setEnabled(False)
        self._capture_id = capture_id
        self._in_full_view = False
        self._completed_regions.clear()
        self._failed_regions.clear()
        self._source_text = ""
        self.canvas.reset_zoom()
        self.canvas.original = image
        self.canvas.translated = image.copy()
        self.canvas.regions = ()
        self.canvas.results = {}
        self.translated_button.setChecked(True)
        self.engine_label.setText("截图翻译")
        self.setWindowTitle("截图翻译 · ManboShot")
        self.switch.hide()
        self.original_button.setEnabled(False)
        self.retry_button.hide()
        self.copy_button.setText("复制图片")
        self.copy_button.setEnabled(True)
        self.full_button.show()
        self.full_button.setEnabled(False)
        self._finished_count = 0
        self._failed_count = 0
        self._set_status_text("正在识别文字...")
        if self.isMaximized() or self.isMinimized():
            self.setWindowState(Qt.WindowNoState)
        self._apply_dialog_theme_and_geometry(image)
        self._set_loading_visual(True, "正在识别图中文字…")
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def show_ocr_empty(self, capture_id: int):
        if capture_id != self._capture_id:
            return
        self.retry_button.setText("重新截图")
        self._set_status_text("未识别到文字")
        self.retry_button.show()
        self.original_button.setEnabled(False)
        self.full_button.hide()
        self.full_button.setEnabled(False)
        self.copy_button.setEnabled(True)
        self._set_loading_visual(False, "未识别到文字，可点击上方“重新截图”重试", is_error=True)

    def start_region_translation(self, capture_id: int, regions, source_text: str, engine=None):
        if capture_id != self._capture_id:
            return
        self._cancel_job()
        self._cancel = threading.Event()
        self._source_text = source_text
        self._started_at = time.monotonic()
        config = load_app_config()
        if self._target is None or engine is None:
            self._target = choose_translation_target(source_text, config)
            self._automatic = config.get("TRANSLATION_TARGET", "auto") == "auto"
        if engine is None:
            self._saved_results.clear()
            if config.get("MERGE_PARAGRAPHS"):
                regions = merge_paragraphs(regions)
        self._engine = engine or config.get("SCREENSHOT_TRANSLATOR", "google")
        self._repair = config.get("REPAIR_BACKGROUND", False)
        self._use_ai = self._engine == "ai"
        self.engine_label.setEnabled(True)
        if self.canvas.original is not None:
            self.canvas.translated = self.canvas.original.copy()
        self.translated_button.setChecked(True)
        self._error_message = ""
        self.engine_label.setText("AI 翻译" if self._use_ai else "Google 翻译")
        self.setWindowTitle(self.engine_label.text() + " · ManboShot")
        self.switch.show()
        self._completed_regions.clear()
        self._failed_regions.clear()
        self.canvas.regions = regions
        self.canvas.label_sizes = list_font_sizes(regions)
        self.canvas.drawn_rects.clear()
        self.canvas.results = {}
        self._finished_count = 0
        self._failed_count = 0
        self.retry_button.hide()
        self.original_button.setEnabled(True)
        self.full_button.show()
        self.full_button.setEnabled(bool(source_text and source_text.strip()))
        self.copy_button.setEnabled(True)
        self._set_status_text(f"翻译中 0/{len(regions)}")
        self._set_loading_visual(True, ai=self._use_ai)
        self.canvas.progress = (0, len(regions))
        self.loading_bar.setRange(0, len(regions))
        self.loading_bar.setValue(0)

        if self._engine == "ocr":
            self.original_button.setEnabled(False)
            self.engine_label.setText("仅识别文字")
            self.setWindowTitle("仅识别文字 · ManboShot")
            self.switch.hide()
            self.full_button.hide()
            self._completed_regions.update(range(len(regions)))
            self._finished_count = len(regions)
            self._set_loading_visual(False)
            self._set_status_text(f"已识别 {len(regions)} 处")
            return
        if self._engine in self._saved_results:
            for index, value in enumerate(self._saved_results[self._engine]):
                self._apply_result(self._job, index, value)
            return
        threading.Thread(
            target=self._translate_regions_worker,
            args=(regions, self._target, self._job, self._cancel, config if self._use_ai else None),
            daemon=True,
        ).start()

    def show_capture(self, image, regions, source_text):
        """兼容直接给定 OCR 结果并展示原位翻译的调用入口。"""
        next_id = self._capture_id + 1
        self.begin_capture(next_id, image)
        self.start_region_translation(next_id, regions, source_text)

    def open_text_only(self, text, engine=None):
        """无可用 OCR 坐标或从主窗重试时，按原文行序复用同一截图引擎。"""
        self._saved_results.clear()
        self._target = None
        self._in_full_view = False
        self._capture_id = -self._job - 1
        lines = tuple(OcrRegion(line, (0, i * 2, 1, 1))
                      for i, line in enumerate(text.splitlines()) if line.strip())
        self.start_region_translation(self._capture_id, lines, text, engine)
        if self._engine == "ocr":
            self._release_capture()
            text_dialog(self, "识别文字", text)
            return
        self._open_full()

    def _translate_regions_worker(self, regions, target, job, cancel, ai_config=None, subset=None):
        indices = {}
        for index, region in enumerate(regions):
            if subset is not None and index not in subset:
                continue
            if cancel.is_set():
                return
            if not _region_needs_translation(region.text, target, automatic=self._automatic):
                self._region_ready.emit(job, index, region.text)
            else:
                key = " ".join(region.text.splitlines()).strip()
                indices.setdefault(key, []).append(index)

        def publish(src, dst):
            for index in indices[src]:
                if cancel.is_set():
                    return
                self._region_ready.emit(job, index, dst)

        if indices:
            translate_texts_batched(list(indices), target, cancel_event=cancel, on_result=publish,
                                    ai_config=ai_config, on_error=lambda msg: self._engine_error.emit(job, msg))

    @Slot(int, str)
    def _record_engine_error(self, job, message):
        if job == self._job:
            self._error_message = message

    @Slot(int, int, str)
    def _apply_result(self, job, index, text):
        if job != self._job or index in self._completed_regions:
            return
        self._completed_regions.add(index)
        self._finished_count += 1
        region = self.canvas.regions[index]
        if not text:
            self._failed_regions.add(index)
            self._failed_count += 1
        elif text != region.text:
            self._pending_regions[index] = text

        total = len(self.canvas.regions)
        if self._finished_count < total:
            if not self._in_full_view:
                self.canvas.progress = (self._finished_count, total)
                self.loading_bar.setValue(self._finished_count)
                self._set_status_text(f"翻译中 {self._finished_count}/{total}")
            return

        # Publish one complete image after layout, regardless of engine or arrival order.
        self.canvas.results.update(self._pending_regions)
        if self._in_full_view:
            self.full_translation_finished.emit(self._full_result())
            self._release_capture()
            return
        if not self.canvas.reflow_article(self._repair):
            for i in sorted(self._pending_regions):
                self.canvas.drawn_rects[i] = draw_translation(
                    self.canvas.translated, self.canvas.original, self.canvas.regions[i].bounds,
                    self._pending_regions[i], self._repair, self.canvas.label_sizes.get(i),
                )
        self._pending_regions.clear()
        self._set_loading_visual(False)
        if self._failed_count == total:
            self.retry_button.setText("重试")
            self.switch.hide()
            self._set_status_text(self._error_message or "原位翻译失败")
            self.retry_button.show()
        elif self._failed_count:
            self._set_status_text(self._error_message or f"{self._failed_count} 处未译")
        else:
            self._set_status_text("翻译完成" if self.canvas.results else "译文与原文相同")
        self.copy_button.setEnabled(True)

    def _toggle_original(self, original):
        self.canvas.show_original = original
        if self.minimal:
            self._refresh_header()
        if self._base_status_text:
            self._set_status_text(self._base_status_text)
        self.copy_button.setEnabled(original or bool(self.canvas.results) or self.canvas.original is not None)
        self.canvas.update()

    def _switch_engine(self, engine):
        if not self.canvas.regions or engine == self._engine:
            return
        if engine == "ai":
            config = load_app_config()
            if not config.get("DOUBAO_API_KEY") or not config.get("DOUBAO_MODEL_EP"):
                text_dialog(self, "AI 翻译", "请先在设置中填写 API Key 和模型名称。")
                return
        if self._finished_count == len(self.canvas.regions) and not self._failed_count:
            self._saved_results[self._engine] = [
                self.canvas.results.get(i, r.text) for i, r in enumerate(self.canvas.regions)
            ]
        self.start_region_translation(self._capture_id, self.canvas.regions, self._source_text, engine)

    def _refresh_tools(self):
        ready = bool(self._source_text) and self._finished_count == len(self.canvas.regions)
        self.retry_failed_action.setEnabled(ready and bool(self._failed_regions))
        self.copy_source.setEnabled(bool(self._source_text))
        self.copy_target.setEnabled(ready and self._engine != "ocr" and bool(self.canvas.results))
        self.bilingual.setEnabled(self.copy_target.isEnabled())

    def _copy_translation(self):
        result = self._full_result()
        QApplication.clipboard().setText(result.get("doubao") or result.get("google", ""))

    def _compare(self):
        from PySide6.QtWidgets import QPlainTextEdit
        dialog = ToolDialog(self)
        dialog.setWindowTitle("双语对照")
        dialog.resize(560, 440)
        view = QPlainTextEdit()
        view.setReadOnly(True)
        view.setPlainText("\n\n".join(
            region.text + "\n" + self.canvas.results[i] if i in self.canvas.results else region.text
            for i, region in enumerate(self.canvas.regions)))
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(18, 12, 18, 18)
        palette = theme_palette(effective_theme(load_app_config()))
        dialog.add_header(layout, palette)
        surface(view, palette["surface"], PANEL, palette["border"])
        view.setStyleSheet(f"background: transparent; color: {palette['text']}; border: none; padding: 10px; font-size: 18px;")
        layout.addWidget(view)
        dialog.exec()
        dialog.deleteLater()

    def _current_image(self):
        return self.canvas.original if self.canvas.show_original else self.canvas.translated

    def _save_image(self):
        image = self._current_image()
        if image is None:
            return
        path, _ = QFileDialog.getSaveFileName(self, "保存图片", "ManboShot.png", "PNG 图片 (*.png)")
        if path and not image.save(path, "PNG"):
            text_dialog(self, "保存失败", "请检查文件路径或写入权限。")

    def _pin(self):
        image = self._current_image()
        if image is None:
            return
        pin = PinnedImageWindow(image, self.canvas.size())
        pin.setWindowIcon(self.windowIcon())
        self._pins.add(pin)
        pin.finished.connect(lambda _: self._pins.discard(pin))
        pin.show()

    def _region_menu(self, pos):
        if self.canvas.original is None or not self.canvas.regions:
            return
        display = self.canvas._image_rect()
        point = QPointF((pos.x()-display.x()) * self.canvas.original.width()/display.width(),
                        (pos.y()-display.y()) * self.canvas.original.height()/display.height())
        for index, region in enumerate(self.canvas.regions):
            if QRectF(self.canvas.region_rect(index)).contains(point):
                break
        else:
            return
        menu = RoundedMenu(self)
        source = menu.addAction("复制此处原文")
        edit = menu.addAction("编辑译文")
        retry = menu.addAction("重新翻译此处")
        ready = self._engine != "ocr" and self._finished_count == len(self.canvas.regions)
        edit.setEnabled(ready)
        retry.setEnabled(ready)
        job = self._job
        action = menu.exec(self.canvas.mapToGlobal(pos))
        menu.deleteLater()
        if job != self._job:
            return
        if action == source:
            QApplication.clipboard().setText(region.text)
        elif action == edit:
            value, ok = text_dialog(self, "编辑译文", region.text,
                                    edit=self.canvas.results.get(index, region.text))
            if ok and value.strip() and job == self._job:
                self._replace_region(index, value.strip())
        elif action == retry:
            self._replace_region(index)

    def _replace_region(self, index, value=None):
        region = self.canvas.regions[index]
        self._started_at = time.monotonic()
        self._completed_regions.discard(index)
        self._finished_count -= 1
        if index in self._failed_regions:
            self._failed_regions.remove(index)
            self._failed_count -= 1
        self.canvas.results.pop(index, None)
        painter = QPainter(self.canvas.translated)
        rect = self.canvas.drawn_rects.pop(index, QRect(*region.bounds))
        painter.drawImage(rect, self.canvas.original, rect)
        painter.end()
        self.canvas.reflow_article(self._repair)
        self.translated_button.setChecked(True)
        self.switch.show()
        self.retry_button.hide()
        self._error_message = ""
        if value:
            self._apply_result(self._job, index, value)
            return
        self.canvas.update()
        self._set_status_text("正在重译…")
        job, cancel, config = self._job, self._cancel, load_app_config()
        target = self._target
        use_ai = self._use_ai

        def retry():
            try:
                if use_ai:
                    source = " ".join(region.text.splitlines()).strip()
                    result = translate_texts_batched(
                        [source], target, cancel_event=cancel, ai_config=config, refresh=True,
                        on_error=lambda message: self._engine_error.emit(job, message),
                    ).get(source, "")
                else:
                    result = _request(cancel, google_translate_text.__wrapped__, region.text, target)
            except Exception as error:
                logger.warning("单区重译失败: %s", type(error).__name__)
                result = ""
            if not cancel.is_set():
                if _untranslated_sentence(region.text, result, target):
                    result = ""
                self._region_ready.emit(job, index, result)
        threading.Thread(target=retry, daemon=True).start()

    def _copy_image(self):
        image = self.canvas.original if self.canvas.show_original else self.canvas.translated
        if image is None:
            return
        QApplication.clipboard().setImage(image)
        self.copy_button.setText("已复制")
        QTimer.singleShot(1200, lambda: self.copy_button.setText("复制" if self.width() < 570 else "复制图片"))

    def keyPressEvent(self, event):
        if self.minimal and event.key() == Qt.Key_Tab:
            self.header_fade.stop()
            self.header_opacity.setOpacity(1)
            event.accept()
            return
        if event.key() == Qt.Key.Key_Space and self._engine != "ocr" and self.original_button.isEnabled():
            if not event.isAutoRepeat():
                (self.translated_button if self.canvas.show_original else self.original_button).click()
            event.accept()
            return
        if event.matches(QKeySequence.StandardKey.Copy) and self.copy_button.isEnabled():
            self._copy_image()
            event.accept()
            return
        super().keyPressEvent(event)

    def _full_result(self):
        # 使用区域坐标还原阅读顺序，保留数字、无需翻译的文字和未译原文。
        rows = []
        for index, region in enumerate(self.canvas.regions):
            x, y, w, h = region.bounds
            # Google full-text view can show completed lines without painting the preview.
            value = self._pending_regions.get(index, self.canvas.results.get(index, region.text))
            if index not in self._completed_regions:
                value = "…"
            rows.append(([(x, y), (x + w, y + h)], value))
        failed = self._failed_count == len(rows)
        result = {
            "preview_id": self._capture_id,
            "target": self._target,
            "untranslated": 0 if failed else self._failed_count,
            "ai_enabled": self._use_ai,
            "google_enabled": not self._use_ai,
        }
        key = "doubao" if self._use_ai else "google"
        result[key + "_loading"] = self._finished_count < len(rows)
        if self._use_ai and result["doubao_loading"]:
            return result
        if failed and self._use_ai:
            result["doubao_error"] = self._error_message or "AI 截图翻译失败"
        else:
            result[key] = "❌ 截图翻译失败，点击“翻译”重试" if failed else restore_layout(rows)
        return result

    def _open_full(self):
        source_text = self._source_text
        if not source_text or self._in_full_view:
            return
        result = self._full_result()
        if self._finished_count < len(self.canvas.regions):
            # 预览转入主窗后让已有请求继续，不再持有图片或启动第二轮翻译。
            self._in_full_view = True
            self.hide()
            self._pulse_timer.stop()
            self.canvas.original = self.canvas.translated = None
        else:
            self.close()
        self.full_translation_requested.emit(source_text, result)

    def _retry_failed(self):
        if not self.canvas.regions:
            self._retry_snipping()
            return
        if not self._failed_regions or self._finished_count != len(self.canvas.regions):
            return
        subset = self._failed_regions.copy()
        self._cancel_job()
        self._cancel = threading.Event()
        self._started_at = time.monotonic()
        self._completed_regions.difference_update(subset)
        self._finished_count = len(self._completed_regions)
        self._failed_count = 0
        self._failed_regions.clear()
        self._error_message = ""
        self.retry_button.hide()
        self.switch.show()
        self.translated_button.setChecked(True)
        self._set_status_text(f"重试 {len(subset)} 处…")
        self._set_loading_visual(True, ai=self._use_ai)
        self.canvas.progress = (self._finished_count, len(self.canvas.regions))
        self.loading_bar.setRange(0, len(self.canvas.regions))
        self.loading_bar.setValue(self._finished_count)
        self.loading_bar.show()
        threading.Thread(
            target=self._translate_regions_worker,
            args=(self.canvas.regions, self._target, self._job,
                  self._cancel, load_app_config() if self._use_ai else None, subset),
            daemon=True,
        ).start()

    def _retry_snipping(self):
        self.close()
        self.retry_snipping_requested.emit()

    def _release_capture(self):
        self._cancel_job()
        self.canvas.original = None
        self.canvas.translated = None
        self.canvas.regions = ()
        self.canvas.results = {}
        self._source_text = ""
        self._saved_results.clear()

    def _cancel_job(self):
        self._cancel.set()
        self._pending_regions.clear()
        self.canvas.loading = False
        self.canvas.ai_waiting = False
        self._job += 1
        self._pulse_timer.stop()
