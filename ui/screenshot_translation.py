import re
import hashlib
import time
from collections import OrderedDict
import threading
from html import escape
from queue import Empty, Queue
from statistics import median

from PySide6.QtCore import QEvent, QPointF, QRect, QRectF, QTimer, Qt, Signal, Slot
from PySide6.QtGui import QImage, QPixmap, QColor, QCursor, QFont, QFontMetrics, QGuiApplication, QKeySequence, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QInputDialog, QMenu, QMessageBox, QButtonGroup, QDialog, QFrame, QHBoxLayout, QSizeGrip, QSizePolicy, QLabel, QProgressBar, QPushButton, QToolTip, QVBoxLayout, QWidget,
)

from core.config import load_app_config, logger
from core.ocr_regions import OcrRegion, restore_layout, merge_paragraphs
from core.translator import (
    choose_translation_target, create_ai_client, friendly_ai_error,
    google_translate_text, translate_screenshot_batch,
)
from ui.theme import theme_palette, effective_theme
from ui.ui_main_window import _tool_icon

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_LETTER_RE = re.compile(r"[A-Za-z\u00C0-\u024F\u0400-\u04FF\u3040-\u30FF\uAC00-\uD7AF]")
_BATCH_MARKER_RE = re.compile(r"\[\[\s*(\d+)\s*\]\]")
_BATCH_MAX_CHARS = 2600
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


def translate_texts_batched(texts: list[str], target: str, cancel_event=None, on_result=None,
                            *, ai_config=None, on_error=None) -> dict[str, str]:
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
    if ai_config is not None:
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
                if key in _ai_cache:
                    results[text] = _ai_cache[key]
                    _ai_cache.move_to_end(key)
        if on_result:
            for text, value in results.items():
                on_result(text, value)
        unique_texts = [text for text in unique_texts if text not in results]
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
        if ai_config is not None and dst:
            with _ai_cache_lock:
                _ai_cache[scope, src] = dst
                if len(_ai_cache) > 256:
                    _ai_cache.popitem(last=False)
        with lock:
            results[src] = dst
        if on_result is not None:
            on_result(src, dst)

    def worker():
        while not cancelled():
            try:
                batch = pending.get_nowait()
            except Empty:
                return
            if ai_config is not None:
                try:
                    parsed = _request(cancel_event, translate_screenshot_batch, client, model, batch, target)
                    if not parsed:
                        raise ValueError("No indexed translations")
                except Exception as error:
                    logger.warning("AI 截图翻译失败: %s", type(error).__name__)
                    if on_error:
                        on_error("AI 返回格式异常" if isinstance(error, ValueError) else friendly_ai_error(error))
                    for src in batch:
                        publish(src, "")
                    continue
                for i, src in enumerate(batch, 1):
                    if i not in parsed and len(batch) > 1:
                        retries.put([src])
                    else:
                        publish(src, parsed.get(i, ""))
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
                if i in parsed:
                    publish(src, parsed[i])
                else:
                    retries.put([src])

    # 共用最多三个请求槽位。单批正常返回时无需再创建线程。
    def run_pending():
        helpers = [threading.Thread(target=worker, daemon=True)
                   for _ in range(min(2, max(0, pending.qsize() - 1)))]
        for helper in helpers:
            helper.start()
        worker()
        for helper in helpers:
            helper.join()

    run_pending()
    if not retries.empty() and not cancelled():
        pending = retries
        run_pending()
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


def draw_translation(image, original, bounds, text, repair=False):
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
        painter.setClipRect(rect)
        painter.setPen(foreground)
        painter.setRenderHint(QPainter.TextAntialiasing)
        text_rect = QRectF(rect.adjusted(1, 0, -1, 0))
        font = QFont("Microsoft YaHei")
        flags = int(Qt.AlignLeft | Qt.AlignVCenter | Qt.TextWrapAnywhere)
        largest = max(6, min(96, round(rect.height() * 0.8)))
        smallest = max(6, min(12, round(largest * 0.62)))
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
    zoom_changed = Signal(int)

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
        self.reset_zoom()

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
        self._failed_regions = set()
        self._source_text = ""
        self._cancel = threading.Event()
        self._region_ready.connect(self._apply_result)
        self._engine_error.connect(self._record_engine_error)
        self.finished.connect(self._release_capture)

        self._pulse_timer = QTimer(self)
        self._pulse_timer.setInterval(420)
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
        self._engine = "google"
        self._pins = set()
        self._started_at = time.monotonic()
        self._repair = False
        self.engine_label = QPushButton("截图翻译")
        self.engine_menu = QMenu(self)
        for name, key in (("Google 翻译", "google"), ("AI 翻译", "ai"), ("仅识别文字", "ocr")):
            self.engine_menu.addAction(name, lambda checked=False, value=key: self._switch_engine(value))
        self.engine_label.setMenu(self.engine_menu)
        self.engine_label.setToolTip("切换当前截图的翻译引擎")
        self.more = QPushButton("更多")
        self.more.setObjectName("moreTools")
        self.tools_menu = QMenu(self)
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
        outer.addWidget(self.shell)
        self.grip = QSizeGrip(self)
        self.grip.setFixedSize(15, 15)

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
        palette = theme_palette(effective_theme(load_app_config()))
        self._icon_color = palette["muted"]
        _tool_icon(self.close_button, "\ue8bb", "关闭", self._icon_color)
        _tool_icon(self.min_button, "\ue921", "最小化", self._icon_color)
        self._refresh_size_icon()
        r = min(palette["control"], 14)
        corner = min(palette["radius"], 20)
        self.setStyleSheet(f"""
            QFrame#previewShell {{ background: {palette['window_bg']}; border: 1px solid {palette['border']};
                border-radius: {corner}px; }}
            QFrame#captureHeader {{ background: {palette['surface']}; border: none;
                border-top-left-radius: {corner}px; border-top-right-radius: {corner}px;
                border-bottom: 1px solid {palette['border']}; }}
            QFrame#windowDivider {{ background: {palette['border']}; border: none; }}
            QMenu {{ background: {palette['surface']}; color: {palette['text']}; border: 1px solid {palette['border']}; padding: 5px; }}
            QMenu::item {{ padding: 6px 16px; }}
            QMenu::item:selected {{ background: {palette['active']}; }}
            QPushButton#engine {{ padding: 0 15px 0 0; color: {palette['text']}; font-size: 14px; font-weight: 700; }}
            QPushButton#moreTools {{ padding-right: 18px; }}
            QPushButton::menu-indicator {{ subcontrol-position: right center; }}
            QLabel#captureStatus {{ color: {palette['muted']}; font-size: 12px; }}
            QFrame#viewSwitch {{ background: {palette['active']}; border: none; border-radius: {r}px; }}
            QPushButton {{ background: transparent; color: {palette['text']}; border: none;
                border-radius: {r}px; padding: 8px 10px; font-size: 13px; }}
            QPushButton:hover {{ background: {palette['active']}; }}
            QFrame#viewSwitch QPushButton {{ color: {palette['muted']}; padding: 0; border-radius: {r-2}px; }}
            QFrame#viewSwitch QPushButton:checked {{ background: {palette['surface']};
                color: {palette['ai_accent']}; font-weight: 600; }}
            QPushButton#fullTranslation:enabled {{ background: {palette['primary']}; color: white; font-weight: 600; }}
            QPushButton#fullTranslation:enabled:hover {{ background: {palette['primary_hover']}; }}
            QPushButton#closePreview:hover {{ background: {palette['active']}; }}
            QPushButton:disabled {{ color: {palette['muted']}; }}
            QProgressBar {{ background: {palette['border']}; border: none; }}
            QProgressBar::chunk {{ background: {palette['primary']}; }}
        """)
        for button in (self.min_button, self.max_button, self.close_button):
            button.setStyleSheet("padding: 0px;")
        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        if screen:
            available = screen.availableGeometry()
            width = min(max(650, image.width() + 24), round(available.width() * 0.9))
            height = min(max(270, image.height() + 88), round(available.height() * 0.85))
            self.resize(width, height)
            self.move(available.center() - self.rect().center())

    def begin_capture(self, capture_id: int, image):
        """截图框选松手后立即打开结果窗，在窗内原位展示 OCR 识别加载状态（不再额外闪出独立加载小窗）。"""
        self._cancel_job()
        self._cancel = threading.Event()
        self._saved_results.clear()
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
        self.canvas.results = {}
        self._finished_count = 0
        self._failed_count = 0
        self.retry_button.hide()
        self.original_button.setEnabled(True)
        self.full_button.show()
        self.full_button.setEnabled(bool(source_text and source_text.strip()))
        self.copy_button.setEnabled(True)
        self._set_status_text(f"翻译中 0/{len(regions)}")
        self._set_loading_visual(True, f"正在翻译图中文字 (0/{len(regions)})…")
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
        target = choose_translation_target(source_text)
        threading.Thread(
            target=self._translate_regions_worker,
            args=(regions, target, self._job, self._cancel, config if self._use_ai else None),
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
        self._in_full_view = False
        self._capture_id = -self._job - 1
        lines = tuple(OcrRegion(line, (0, i * 2, 1, 1))
                      for i, line in enumerate(text.splitlines()) if line.strip())
        self.start_region_translation(self._capture_id, lines, text, engine)
        if self._engine == "ocr":
            self._release_capture()
            QMessageBox.information(self, "识别文字", text)
            return
        self._open_full()

    def _translate_regions_worker(self, regions, target, job, cancel, ai_config=None, subset=None):
        indices = {}
        for index, region in enumerate(regions):
            if subset is not None and index not in subset:
                continue
            if cancel.is_set():
                return
            if not _region_needs_translation(region.text, target):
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
            if not self._in_full_view:
                draw_translation(self.canvas.translated, self.canvas.original, region.bounds, text, self._repair)
            self.canvas.results[index] = text
            self.canvas.update()
        total = len(self.canvas.regions)
        if self._in_full_view:
            if self._finished_count == total:
                self.full_translation_finished.emit(self._full_result())
                self._release_capture()
            return
        if self._finished_count < total:
            self.loading_bar.setValue(self._finished_count)
            if self.canvas.results and self.canvas.overlay_text:
                self.canvas.overlay_text = ""
                self._pulse_timer.stop()
                self.canvas.update()
            elif not self.canvas.results:
                self.canvas.overlay_text = f"正在翻译图中文字 ({self._finished_count}/{total})…"
            self._set_status_text(f"翻译中 {self._finished_count}/{total}")
        else:
            self._set_loading_visual(False)
            if self._failed_count == total:
                self.retry_button.setText("重试")
                self.switch.hide()
                self._set_status_text(self._error_message or "原位翻译失败")
                self.retry_button.show()
            elif self._failed_count:
                self._set_status_text(self._error_message or f"{self._failed_count} 处未译")
            else:
                self._set_status_text("翻译完成")
        self.copy_button.setEnabled(True)

    def _toggle_original(self, original):
        self.canvas.show_original = original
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
                QMessageBox.information(self, "AI 翻译", "请先在设置中填写 API Key 和模型名称。")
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
        dialog = QDialog(self)
        dialog.setWindowTitle("双语对照")
        dialog.resize(560, 440)
        view = QPlainTextEdit()
        view.setReadOnly(True)
        view.setPlainText("\n\n".join(
            region.text + "\n" + self.canvas.results[i] if i in self.canvas.results else region.text
            for i, region in enumerate(self.canvas.regions)))
        QVBoxLayout(dialog).addWidget(view)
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
            QMessageBox.warning(self, "保存失败", "请检查文件路径或写入权限。")

    def _pin(self):
        image = self._current_image()
        if image is None:
            return
        pin = QDialog(None, Qt.Window | Qt.WindowStaysOnTopHint)
        pin.setAttribute(Qt.WA_DeleteOnClose)
        pin.setWindowIcon(self.windowIcon())
        pin.setWindowTitle("ManboShot · 已固定")
        pin.resize(self.canvas.size())
        canvas = ScreenshotCanvas(pin)
        canvas.original = canvas.translated = image.copy()
        QVBoxLayout(pin).addWidget(canvas)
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
            if QRectF(*region.bounds).contains(point):
                break
        else:
            return
        menu = QMenu(self)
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
            value, ok = QInputDialog.getMultiLineText(self, "编辑译文", region.text,
                                                     self.canvas.results.get(index, region.text))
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
        rect = QRect(*region.bounds)
        painter.drawImage(rect, self.canvas.original, rect)
        painter.end()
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
        target = choose_translation_target(self._source_text)
        use_ai = self._use_ai

        def retry():
            try:
                if use_ai:
                    client = create_ai_client(config)
                    result = _request(cancel, translate_screenshot_batch, client,
                                      config["DOUBAO_MODEL_EP"], [region.text], target).get(1, "")
                else:
                    result = _request(cancel, google_translate_text.__wrapped__, region.text, target)
            except Exception as error:
                logger.warning("单区重译失败: %s", type(error).__name__)
                result = ""
            if not cancel.is_set():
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
            value = self.canvas.results.get(index, region.text) if index in self._completed_regions else "…"
            rows.append(([(x, y), (x + w, y + h)], value))
        failed = self._failed_count == len(rows)
        result = {
            "preview_id": self._capture_id,
            "untranslated": 0 if failed else self._failed_count,
            "ai_enabled": self._use_ai,
            "google_enabled": not self._use_ai,
        }
        key = "doubao" if self._use_ai else "google"
        result[key + "_loading"] = self._finished_count < len(rows)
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
        self.loading_bar.setRange(0, len(self.canvas.regions))
        self.loading_bar.setValue(self._finished_count)
        self.loading_bar.show()
        threading.Thread(
            target=self._translate_regions_worker,
            args=(self.canvas.regions, choose_translation_target(self._source_text), self._job,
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
        self._job += 1
        self._pulse_timer.stop()
