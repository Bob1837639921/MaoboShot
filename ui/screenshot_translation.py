import re
import threading
from html import escape
from queue import Empty, Queue
from statistics import median

from PySide6.QtCore import QEvent, QRect, QRectF, QTimer, Qt, Signal, Slot
from PySide6.QtGui import QColor, QCursor, QFont, QFontMetrics, QGuiApplication, QKeySequence, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication, QDialog, QHBoxLayout, QLabel, QProgressBar, QPushButton, QToolTip, QVBoxLayout, QWidget,
)

from core.config import load_app_config, logger
from core.translator import choose_translation_target, google_translate_text
from ui.theme import theme_palette

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_LETTER_RE = re.compile(r"[A-Za-z\u00C0-\u024F\u0400-\u04FF\u3040-\u30FF\uAC00-\uD7AF]")
_BATCH_MARKER_RE = re.compile(r"\[\[\s*(\d+)\s*\]\]")
_BATCH_MAX_CHARS = 2600


def _region_needs_translation(text: str, target: str) -> bool:
    """过滤纯数字/纯符号，或已完全处于目标语言的文本块，避免无意义的请求与像素覆盖。"""
    cleaned = (text or "").strip()
    if not cleaned:
        return False
    has_cjk = bool(_CJK_RE.search(cleaned))
    has_letter = bool(_LETTER_RE.search(cleaned))
    if not has_cjk and not has_letter:
        return False
    if target == "zh-CN" and has_cjk and not has_letter:
        return False
    if target == "en" and has_letter and not has_cjk:
        return False
    return True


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


def translate_texts_batched(texts: list[str], target: str, cancel_event=None) -> dict[str, str]:
    """将多条 OCR 区域文本用 [[k]] 编号锚点合并请求翻译；缺失项自动降级逐条翻译，彻底杜绝串行与漏译。"""
    unique_texts: list[str] = []
    seen: set[str] = set()
    for raw in texts:
        single_line = " ".join((raw or "").splitlines()).strip()
        if single_line and single_line not in seen:
            seen.add(single_line)
            unique_texts.append(single_line)

    if not unique_texts:
        return {}

    if len(unique_texts) == 1:
        item = unique_texts[0]
        try:
            return {item: google_translate_text(item, target).strip()}
        except Exception as error:
            logger.warning("截图原位翻译失败: %s", type(error).__name__)
            return {item: ""}

    batches: list[list[str]] = []
    current_batch: list[str] = []
    current_len = 0
    for item in unique_texts:
        entry_len = len(item) + 10
        if current_batch and (len(current_batch) >= 20 or current_len + entry_len > _BATCH_MAX_CHARS):
            batches.append(current_batch)
            current_batch = []
            current_len = 0
        current_batch.append(item)
        current_len += entry_len
    if current_batch:
        batches.append(current_batch)

    results: dict[str, str] = {}
    fallback_items: list[str] = []

    for batch in batches:
        if cancel_event is not None and cancel_event.is_set():
            return results
        if len(batch) == 1:
            fallback_items.append(batch[0])
            continue
        joined = "\n".join(f"[[{i}]] {src}" for i, src in enumerate(batch, start=1))
        try:
            translated_block = google_translate_text(joined, target)
            parsed = _parse_indexed_batch_translation(translated_block, len(batch))
            for i, src in enumerate(batch, start=1):
                dst = parsed.get(i, "")
                if dst:
                    results[src] = dst
                else:
                    fallback_items.append(src)
            continue
        except Exception as error:
            logger.warning("截图批量原位翻译降级为逐条请求: %s", type(error).__name__)
        fallback_items.extend(batch)

    if fallback_items and (cancel_event is None or not cancel_event.is_set()):
        pending: Queue[str] = Queue()
        for item in fallback_items:
            pending.put(item)
        lock = threading.Lock()

        def _worker():
            while cancel_event is None or not cancel_event.is_set():
                try:
                    src = pending.get_nowait()
                except Empty:
                    return
                try:
                    dst = google_translate_text(src, target).strip()
                except Exception as error:
                    logger.warning("截图原位翻译失败: %s", type(error).__name__)
                    dst = ""
                with lock:
                    results[src] = dst

        workers = [
            threading.Thread(target=_worker, daemon=True)
            for _ in range(min(3, len(fallback_items)))
        ]
        for w in workers:
            w.start()
        for w in workers:
            w.join()

    return results


def draw_translation(image, original, bounds, text):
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
    painter = QPainter(image)
    try:
        painter.fillRect(rect, background)
        painter.setClipRect(rect)
        painter.setPen(foreground)
        painter.setRenderHint(QPainter.TextAntialiasing)
        text_rect = QRectF(rect.adjusted(1, 0, -1, 0))
        font = QFont("Microsoft YaHei")
        flags = int(Qt.AlignLeft | Qt.AlignVCenter | Qt.TextWrapAnywhere)
        largest = max(6, min(96, round(rect.height() * 0.8)))
        smallest = max(6, round(largest * 0.62))
        for size in range(largest, smallest - 1, -1):
            font.setPixelSize(size)
            painter.setFont(font)
            if painter.boundingRect(text_rect, flags, text).height() <= rect.height():
                painter.drawText(text_rect, flags, text)
                break
        else:
            label = QFontMetrics(font).elidedText(text, Qt.ElideRight, max(0, int(text_rect.width())))
            painter.drawText(text_rect, int(Qt.AlignLeft | Qt.AlignVCenter), label)
    finally:
        painter.end()


class ScreenshotCanvas(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.original = None
        self.translated = None
        self.regions = ()
        self.results = {}
        self.show_original = False
        self.overlay_text = ""
        self.overlay_is_error = False
        self.pulse_phase = 0
        self.setMinimumHeight(160)

    def _image_rect(self):
        scale = min(self.width() / self.original.width(), self.height() / self.original.height(), 2)
        width, height = self.original.width() * scale, self.original.height() * scale
        return QRectF((self.width() - width) / 2, (self.height() - height) / 2, width, height)

    def paintEvent(self, event):
        if self.original is None:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        image = self.original if self.show_original else self.translated
        img_rect = self._image_rect()
        painter.drawImage(img_rect, image, QRectF(image.rect()))

        if self.overlay_text:
            if not self.overlay_is_error:
                # 识别/翻译进行中给图片蒙一层极轻柔的呼吸暗角，凸显正在处理
                painter.fillRect(img_rect, QColor(15, 23, 42, 42))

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

            bg_color = QColor(127, 29, 29, 224) if self.overlay_is_error else QColor(15, 23, 42, 214)
            border_color = QColor(248, 113, 113, 180) if self.overlay_is_error else QColor(96, 165, 250, 165)
            painter.setBrush(bg_color)
            painter.setPen(QPen(border_color, 1))
            painter.drawRoundedRect(pill_rect, 17, 17)

            # 左侧状态呼吸圆点
            dot_alpha = 235 if self.overlay_is_error else (140 + (self.pulse_phase % 2) * 105)
            dot_color = QColor(248, 113, 113, dot_alpha) if self.overlay_is_error else QColor(56, 189, 248, dot_alpha)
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
                    if QRectF(QRect(*self.regions[index].bounds)).contains(x, y):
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


class ScreenshotTranslationDialog(QDialog):
    full_translation_requested = Signal(str)
    retry_snipping_requested = Signal()
    _region_ready = Signal(int, int, str)

    def __init__(self):
        super().__init__()
        self.setWindowTitle("截图原位翻译 · ManboShot")
        self.setFont(QFont("Microsoft YaHei UI"))
        self.setWindowFlag(Qt.WindowStaysOnTopHint)
        self.setMinimumSize(380, 250)
        self._job = 0
        self._capture_id = 0
        self._source_text = ""
        self._cancel = threading.Event()
        self._region_ready.connect(self._apply_result)
        self.finished.connect(self._cancel_job)

        self._pulse_timer = QTimer(self)
        self._pulse_timer.setInterval(420)
        self._pulse_timer.timeout.connect(self._tick_pulse)

        self.canvas = ScreenshotCanvas(self)
        self.status = QLabel()
        self._base_status_text = ""
        self.retry_button = QPushButton("重新截图")
        self.retry_button.clicked.connect(self._retry_snipping)
        self.retry_button.hide()
        self.original_button = QPushButton("查看原图 (Space)")
        self.original_button.setCheckable(True)
        self.original_button.toggled.connect(self._toggle_original)
        self.copy_button = QPushButton("复制图片")
        self.copy_button.clicked.connect(self._copy_image)
        self.full_button = QPushButton("打开完整翻译")
        self.full_button.clicked.connect(self._open_full)

        for btn in (self.retry_button, self.original_button, self.copy_button, self.full_button):
            btn.setFocusPolicy(Qt.NoFocus)
            btn.setCursor(Qt.PointingHandCursor)

        self.loading_bar = QProgressBar(self)
        self.loading_bar.setTextVisible(False)
        self.loading_bar.setFixedHeight(4)
        self.loading_bar.hide()

        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        toolbar.addWidget(self.status, 1)
        toolbar.addWidget(self.retry_button)
        toolbar.addWidget(self.original_button)
        toolbar.addWidget(self.copy_button)
        toolbar.addWidget(self.full_button)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)
        layout.addLayout(toolbar)
        layout.addWidget(self.loading_bar)
        layout.addWidget(self.canvas, 1)

    def _tick_pulse(self):
        self.canvas.pulse_phase += 1
        self.canvas.update()

    def _set_loading_visual(self, active: bool, overlay_text: str = "", is_error: bool = False):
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
        if self.canvas.show_original and not self.loading_bar.isVisible():
            self.status.setText(f"{text} · 当前显示原图")
        else:
            self.status.setText(text)

    def _apply_dialog_theme_and_geometry(self, image):
        palette = theme_palette(load_app_config().get("THEME", "light"))
        self.setStyleSheet(f"""
            QDialog {{ background: {palette['surface_subtle']}; }}
            QLabel {{ color: {palette['text']}; font-weight: 500; }}
            QPushButton {{ color: {palette['text']}; background: {palette['surface']};
                border: 1px solid {palette['border']}; border-radius: 6px; padding: 6px 12px; }}
            QPushButton:hover {{ border-color: {palette['primary']}; }}
            QPushButton:checked {{ background: {palette['primary']}; color: #FFFFFF;
                border-color: {palette['primary']}; font-weight: 600; }}
            QPushButton:checked:hover {{ background: {palette['primary_hover']};
                border-color: {palette['primary_hover']}; }}
            QPushButton:disabled {{ color: {palette['muted']}; }}
            QProgressBar {{ background: {palette['border']}; border: none; border-radius: 2px; }}
            QProgressBar::chunk {{ background: {palette['primary']}; border-radius: 2px; }}
        """)
        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        if screen:
            available = screen.availableGeometry()
            width = min(max(500, image.width() + 24), round(available.width() * 0.9))
            height = min(max(300, image.height() + 76), round(available.height() * 0.85))
            self.resize(width, height)
            self.move(available.center() - self.rect().center())

    def begin_capture(self, capture_id: int, image):
        """截图框选松手后立即打开结果窗，在窗内原位展示 OCR 识别加载状态（不再额外闪出独立加载小窗）。"""
        self._cancel_job()
        self._cancel = threading.Event()
        self._capture_id = capture_id
        self._source_text = ""
        self.canvas.original = image
        self.canvas.translated = image.copy()
        self.canvas.regions = ()
        self.canvas.results = {}
        self.original_button.setChecked(False)
        self.original_button.setText("查看原图 (Space)")
        self.original_button.setEnabled(False)
        self.retry_button.hide()
        self.copy_button.setText("复制图片")
        self.copy_button.setEnabled(True)
        self.full_button.setEnabled(False)
        self._finished_count = 0
        self._failed_count = 0
        self._set_status_text("正在识别文字...")
        self._apply_dialog_theme_and_geometry(image)
        self._set_loading_visual(True, "正在识别图中文字…")
        self.show()
        self.raise_()
        self.activateWindow()

    def show_ocr_empty(self, capture_id: int):
        if capture_id != self._capture_id:
            return
        self._set_status_text("未识别到文字")
        self.retry_button.show()
        self.original_button.setEnabled(False)
        self.full_button.setEnabled(False)
        self.copy_button.setEnabled(True)
        self._set_loading_visual(False, "未识别到文字，可点击上方“重新截图”重试", is_error=True)

    def start_region_translation(self, capture_id: int, regions, source_text: str):
        if capture_id != self._capture_id:
            return
        self._cancel_job()
        self._cancel = threading.Event()
        self._source_text = source_text
        self.canvas.regions = regions
        self.canvas.results = {}
        self._finished_count = 0
        self._failed_count = 0
        self.retry_button.hide()
        self.original_button.setEnabled(True)
        self.full_button.setEnabled(bool(source_text and source_text.strip()))
        self.copy_button.setEnabled(True)
        self._set_status_text(f"翻译中 0/{len(regions)}")
        self._set_loading_visual(True, f"正在翻译图中文字 (0/{len(regions)})…")

        target = choose_translation_target(source_text)
        threading.Thread(
            target=self._translate_regions_worker,
            args=(regions, target, self._job, self._cancel),
            daemon=True,
        ).start()

    def show_capture(self, image, regions, source_text):
        """兼容直接给定 OCR 结果并展示原位翻译的调用入口。"""
        next_id = self._capture_id + 1
        self.begin_capture(next_id, image)
        self.start_region_translation(next_id, regions, source_text)

    def _translate_regions_worker(self, regions, target, job, cancel):
        translatable_indices = []
        norm_map = {}
        for index, region in enumerate(regions):
            if cancel.is_set():
                return
            if not _region_needs_translation(region.text, target):
                # 无需翻译的区域（纯数字/符号或已是目标语言）保持原样，不计入失败
                self._region_ready.emit(job, index, region.text)
            else:
                norm_key = " ".join(region.text.splitlines()).strip()
                norm_map[index] = norm_key
                translatable_indices.append(index)

        if not translatable_indices or cancel.is_set():
            return

        translated_lookup = translate_texts_batched(
            [norm_map[idx] for idx in translatable_indices],
            target,
            cancel_event=cancel,
        )
        for index in translatable_indices:
            if cancel.is_set():
                return
            self._region_ready.emit(job, index, translated_lookup.get(norm_map[index], ""))

    @Slot(int, int, str)
    def _apply_result(self, job, index, text):
        if job != self._job:
            return
        self._finished_count += 1
        region = self.canvas.regions[index]
        if not text:
            self._failed_count += 1
        elif text != region.text:
            draw_translation(self.canvas.translated, self.canvas.original, region.bounds, text)
            self.canvas.results[index] = text
            self.canvas.update()
        total = len(self.canvas.regions)
        if self._finished_count < total:
            self._set_loading_visual(True, f"正在翻译图中文字 ({self._finished_count}/{total})…")
            self._set_status_text(f"翻译中 {self._finished_count}/{total}")
        else:
            self._set_loading_visual(False)
            if self._failed_count == total:
                self._set_status_text("原位翻译失败")
                self.retry_button.show()
            elif self._failed_count:
                self._set_status_text(f"{self._failed_count} 处未译")
            else:
                self._set_status_text("翻译完成")
        self.copy_button.setEnabled(True)

    def _toggle_original(self, original):
        self.canvas.show_original = original
        self.original_button.setText("查看译图 (Space)" if original else "查看原图 (Space)")
        if self._base_status_text:
            self._set_status_text(self._base_status_text)
        self.copy_button.setEnabled(original or bool(self.canvas.results) or self.canvas.original is not None)
        self.canvas.update()

    def _copy_image(self):
        image = self.canvas.original if self.canvas.show_original else self.canvas.translated
        if image is None:
            return
        QApplication.clipboard().setImage(image)
        self.copy_button.setText("已复制")
        QTimer.singleShot(1200, lambda: self.copy_button.setText("复制图片"))

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Space and self.original_button.isEnabled():
            self.original_button.toggle()
            event.accept()
            return
        if event.matches(QKeySequence.StandardKey.Copy) and self.copy_button.isEnabled():
            self._copy_image()
            event.accept()
            return
        super().keyPressEvent(event)

    def _open_full(self):
        source_text = self._source_text
        if not source_text:
            return
        self.close()
        self.full_translation_requested.emit(source_text)

    def _retry_snipping(self):
        self.close()
        self.retry_snipping_requested.emit()

    def _cancel_job(self):
        self._cancel.set()
        self._job += 1
        self._pulse_timer.stop()
