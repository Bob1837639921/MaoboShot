import threading
from PySide6.QtWidgets import QWidget
from PySide6.QtCore import Qt, Signal, QPoint, QRect
from PySide6.QtGui import QPainter, QColor, QPen, QGuiApplication, QPixmap, QFont, QCursor, QImage

from core.ocr_engine import HAS_OCR, recognize_screenshot
from core.config import logger
from core.ocr_regions import restore_layout, screenshot_regions
from utils.desktop import (
    WINDOWS,
    WM_LBUTTONDOWN, WM_LBUTTONUP, WM_MOUSEMOVE, WM_RBUTTONUP,
    SnippingMouseHook, monitor_pixel_bounds,
)


def qimage_to_bgr_array(qimage: QImage):
    """将 QImage 直接转换为连续的 BGR uint8 numpy 数组，省去 PNG 内存编解码与 PIL 中转开销。"""
    import numpy as np

    converted = qimage.convertToFormat(QImage.Format.Format_BGR888)
    width = converted.width()
    height = converted.height()
    bytes_per_line = converted.bytesPerLine()
    ptr = converted.constBits()
    arr = np.frombuffer(ptr, dtype=np.uint8).reshape((height, bytes_per_line))
    return arr[:, : width * 3].reshape((height, width, 3)).copy()


def build_snipping_cursor(dpr: float = 1.0) -> QCursor:
    """构建黑边白芯+亮青准星的高对比度十字光标，彻底解决系统默认 XOR 十字在灰底/白底遮罩下隐身的问题。"""
    dpr = max(1.0, float(dpr or 1.0))
    logical_size = 33
    center = logical_size // 2  # 16
    px_size = max(logical_size, round(logical_size * dpr))

    pixmap = QPixmap(px_size, px_size)
    pixmap.setDevicePixelRatio(dpr)
    pixmap.fill(Qt.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)

    gap = 4
    outer = 14
    arms = (
        (center - outer, center, center - gap, center),
        (center + gap, center, center + outer, center),
        (center, center - outer, center, center - gap),
        (center, center + gap, center, center + outer),
    )

    # 1. 外层深黑高不透明度描边（在纯白、浅色及半透明灰遮罩上锐利醒目）
    painter.setPen(QPen(QColor(0, 0, 0, 240), 4.6, Qt.SolidLine, Qt.RoundCap))
    for x1, y1, x2, y2 in arms:
        painter.drawLine(x1, y1, x2, y2)

    # 2. 内层纯白高亮内芯（在纯黑、深色编辑器与暗色壁纸上清晰醒目）
    painter.setPen(QPen(QColor(255, 255, 255, 255), 2.0, Qt.SolidLine, Qt.RoundCap))
    for x1, y1, x2, y2 in arms:
        painter.drawLine(x1, y1, x2, y2)

    # 3. 中心黑环衬底 + 亮青色准星圆点（精准指示落点且不遮挡文字）
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(0, 0, 0, 230))
    painter.drawEllipse(center - 2, center - 2, 5, 5)
    painter.setBrush(QColor(0, 229, 255, 255))
    painter.drawEllipse(center - 1, center - 1, 3, 3)

    painter.end()
    return QCursor(pixmap, center, center)


class SnippingWidget(QWidget):
    ocr_started_signal = Signal(int, object)
    ocr_finished_signal = Signal(int, str, object, object)
    live_selected = Signal(object, object)
    live_requested = False
    _native_pointer = Signal(int, int, int, int)

    def __init__(self):
        super().__init__()
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setCursor(build_snipping_cursor())
        self.start_pos = None
        self.end_pos = None
        self.is_drawing = False
        self.original_pixmap = None
        self.capture_id = 0
        self._mouse_hook = None
        self._monitor_bounds = None
        self._pointer_session = 0
        self._native_pointer.connect(self._handle_native_pointer, Qt.QueuedConnection)

    def start_capture(self):
        self.start_pos = None
        self.end_pos = None
        self.is_drawing = False

        # 获取当前鼠标所在的屏幕
        cursor_pos = QCursor.pos()
        screen = QGuiApplication.screenAt(cursor_pos)
        if not screen:
            screen = QGuiApplication.primaryScreen()

        if screen:
            self.setCursor(build_snipping_cursor(screen.devicePixelRatio()))
            # Cover the active screen directly; fullscreen state can jump to the wrong monitor.
            self.hide()
            self.setWindowState(Qt.WindowNoState)
            self.setGeometry(screen.geometry())
            self.original_pixmap = screen.grabWindow(0)
            if self.original_pixmap.isNull():
                logger.error("截图失败：未获取到屏幕图像。")
                return

            self.show()
            self.raise_()
            self.activateWindow()
            if not WINDOWS:
                return
            try:
                self._monitor_bounds = monitor_pixel_bounds(int(self.winId()))
                self._pointer_session += 1
                session = self._pointer_session
                self._mouse_hook = SnippingMouseHook(
                    self._monitor_bounds,
                    lambda message, x, y: self._native_pointer.emit(session, message, x, y),
                )
            except OSError:
                logger.warning("无法接管截图选区的鼠标输入。", exc_info=True)

    def _handle_native_pointer(self, session, message, x, y):
        if session != self._pointer_session or not self.isVisible():
            return
        left, top, right, bottom = self._monitor_bounds
        position = QPoint(
            (x - left) * self.width() // (right - left),
            (y - top) * self.height() // (bottom - top),
        )
        if message == WM_LBUTTONDOWN:
            self._begin_selection(position)
        elif message == WM_MOUSEMOVE:
            self._move_selection(position)
        elif message == WM_LBUTTONUP:
            self._finish_selection(position)
        elif message == WM_RBUTTONUP:
            self.close()

    def _pixmap_source_rect(self, logical_rect):
        """Map widget logical coordinates to the grabbed pixmap's pixel coordinates."""
        if not self.original_pixmap or self.width() <= 0 or self.height() <= 0:
            return QRect()

        bounded = logical_rect.normalized().intersected(self.rect())
        if bounded.isEmpty():
            return QRect()

        scale_x = self.original_pixmap.width() / self.width()
        scale_y = self.original_pixmap.height() / self.height()
        left = round(bounded.left() * scale_x)
        top = round(bounded.top() * scale_y)
        right = round((bounded.right() + 1) * scale_x)
        bottom = round((bounded.bottom() + 1) * scale_y)

        return QRect(
            left,
            top,
            max(1, right - left),
            max(1, bottom - top),
        ).intersected(self.original_pixmap.rect())

    def paintEvent(self, event):
        if not self.original_pixmap:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        # 1. 绘制底层原图
        painter.drawPixmap(self.rect(), self.original_pixmap, self.original_pixmap.rect())

        # 2. 绘制半透明黑色遮罩 (稍微调深以凸显高亮区域)
        painter.fillRect(self.rect(), QColor(0, 0, 0, 120))

        if self.start_pos and self.end_pos:
            rect = QRect(self.start_pos, self.end_pos).normalized()

            # 3. 抠出选中的区域 (去除遮罩)
            source_rect = self._pixmap_source_rect(rect)
            if not source_rect.isEmpty():
                painter.drawPixmap(rect, self.original_pixmap, source_rect)

            # 4. 绘制现代化高亮边框 (Snipaste风格的蓝色 + 内部细白线增加对比度)
            painter.setPen(QPen(QColor(26, 115, 232), 2))  # Google Blue
            painter.drawRect(rect)

            painter.setPen(QPen(QColor(255, 255, 255), 1))
            painter.drawRect(rect.adjusted(2, 2, -2, -2))

            # 5. 绘制选区尺寸信息标签
            size_text = f"{rect.width()} × {rect.height()}"
            painter.setFont(QFont("Segoe UI", 9, QFont.Bold))
            fm = painter.fontMetrics()
            text_rect = fm.boundingRect(size_text)

            padding = 4
            bg_rect = QRect(
                rect.left(),
                rect.top() - text_rect.height() - padding * 2 - 4,
                text_rect.width() + padding * 2,
                text_rect.height() + padding * 2,
            )

            # 防止标签超出屏幕上边缘
            if bg_rect.top() < 0:
                bg_rect.moveTop(rect.top() + 4)
                bg_rect.moveLeft(rect.left() + 4)

            painter.fillRect(bg_rect, QColor(0, 0, 0, 180))
            painter.setPen(QPen(Qt.white))
            painter.drawText(bg_rect, Qt.AlignCenter, size_text)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._begin_selection(event.position().toPoint())
        elif event.button() == Qt.RightButton:
            # 右键随时取消截图
            self.close()

    def mouseMoveEvent(self, event):
        self._move_selection(event.position().toPoint())

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._finish_selection(event.position().toPoint())

    def _begin_selection(self, position):
        self.start_pos = position
        self.end_pos = position
        self.is_drawing = True
        self.update()

    def _move_selection(self, position):
        if self.is_drawing:
            self.end_pos = position
            self.update()

    def _finish_selection(self, position):
        if not self.is_drawing:
            return
        self.is_drawing = False
        self.end_pos = position
        left = min(self.start_pos.x(), position.x())
        top = min(self.start_pos.y(), position.y())
        width = abs(position.x() - self.start_pos.x())
        height = abs(position.y() - self.start_pos.y())
        if width > 10 and height > 10:
            self.process_image(left, top, width, height)
        self.close()

    def hideEvent(self, event):
        if self._mouse_hook is not None:
            self._mouse_hook.close()
            self._mouse_hook = None
        super().hideEvent(event)

    def closeEvent(self, event):
        # 截图完成或取消后立即释放全屏原图缓存，避免常驻托盘期间占用数十 MB 内存
        self.original_pixmap = None
        super().closeEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(event)

    def process_image(self, x, y, w, h):
        if not HAS_OCR:
            return
        if self.live_requested:
            self.live_requested = False
            self.live_selected.emit(self.screen(), QRect(x, y, w, h))
            return
        crop_rect = self._pixmap_source_rect(QRect(x, y, w, h))
        if crop_rect.isEmpty():
            return
        self.submit_image(self.original_pixmap.copy(crop_rect).toImage())

    def submit_image(self, image):
        if image.isNull() or not HAS_OCR:
            return
        self.capture_id += 1
        capture_id = self.capture_id
        image.setDevicePixelRatio(1)
        self.ocr_started_signal.emit(capture_id, image)

        # Start OCR in background thread
        threading.Thread(
            target=self._run_ocr_thread, args=(capture_id, image), daemon=True
        ).start()

    def _restore_layout(self, ocr_result):
        return restore_layout(ocr_result)

    def _run_ocr_thread(self, capture_id, image):
        try:
            result = recognize_screenshot(qimage_to_bgr_array(image), lambda: capture_id != self.capture_id)
            if result:
                text = self._restore_layout(result)
                regions = screenshot_regions(result, image.width(), image.height())
                self.ocr_finished_signal.emit(capture_id, text if text.strip() else "", image, regions)
            else:
                self.ocr_finished_signal.emit(capture_id, "", None, ())
        except Exception as e:
            logger.error(f"OCR 处理失败: {e}", exc_info=True)
            self.ocr_finished_signal.emit(capture_id, "", None, ())
