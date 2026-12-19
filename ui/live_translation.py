"""Opt-in live captions. Only one frame can be in flight per window."""
from concurrent.futures import Future
import threading
import time

from PySide6.QtCore import QRect, Qt, QTimer
from PySide6.QtGui import QCursor, QGuiApplication
from PySide6.QtWidgets import QLabel, QPushButton, QHBoxLayout, QVBoxLayout, QTextBrowser

from core.config import load_app_config, logger
from core.ocr_engine import recognize_screenshot
from core.ocr_regions import restore_layout
from core.translator import choose_translation_target
from ui.screenshot_translation import translate_texts_batched
from ui.corners import PANEL, ToolDialog, surface
from ui.theme import effective_theme, theme_palette
from ui.snipping_widget import qimage_to_bgr_array


# 后台只持有帧数据和纯 Python 结果容器，永远不访问或释放窗口。
def _process_frame(result, image, cancel, previous, engine, config):
    source, output = "", ""
    try:
        rows = recognize_screenshot(qimage_to_bgr_array(image), cancel.is_set)
        source = restore_layout(rows).strip() if rows else ""
        if source and source != previous and not cancel.is_set():
            output = source
            if engine != "ocr":
                target = choose_translation_target(source, config)
                value = " ".join(source.splitlines())
                output = translate_texts_batched([value], target, cancel_event=cancel,
                                                 ai_config=config if engine == "ai" else None).get(value)
                if not output:
                    source, output = "", "翻译失败，暂停后继续可重试"
        elif not source:
            output = "等待文字…"
    except Exception:
        source, output = "", "识别失败，请检查区域"
    result.set_result((cancel, source, output))


class LiveTranslation(ToolDialog):
    def __init__(self, screen=None, rect=None):
        super().__init__(None, Qt.Tool | Qt.WindowStaysOnTopHint | Qt.WindowCloseButtonHint)
        self.setAttribute(Qt.WA_QuitOnClose, False)
        self.setAttribute(Qt.WA_DeleteOnClose, False)
        self.monitor, self.region = screen, rect
        self.config = load_app_config()
        self.engine = self.config.get("SCREENSHOT_TRANSLATOR", "google")
        mode = "鼠标跟随 · 420 × 88" if rect is None else "区域字幕"
        from ui.brand import app_icon
        self.setWindowIcon(app_icon())
        self.setWindowTitle(f"{mode} · {self.engine.upper()}")
        self.output = QTextBrowser()
        self.output.setOpenExternalLinks(False)
        self.output.setPlainText("仅在本机识别文字。" if self.engine == "ocr" else
                                 "开始后会持续将识别文字发送到所选翻译服务，可能产生费用。")
        self.button = QPushButton("开始")
        if self.engine == "ai" and not all(self.config.get(key, "").strip()
                                           for key in ("DOUBAO_API_KEY", "DOUBAO_MODEL_EP")):
            self.button.setEnabled(False)
            self.output.setPlainText("请在设置中填写 AI 密钥和模型，或切换到 Google 或仅识别模式。")
        self.status = QLabel("等待开始")
        self.copy = QPushButton("复制")
        self.copy.setEnabled(False)
        self.copy.clicked.connect(lambda: QGuiApplication.clipboard().setText(self.output.toPlainText()))
        for button in (self.copy, self.button):
            button.setAutoDefault(False)
            button.setCursor(Qt.PointingHandCursor)
        self.button.setObjectName("liveAction")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        palette = theme_palette(effective_theme(self.config))
        self.add_header(layout, palette)
        surface(self.output, palette["surface"], PANEL, palette["border"])
        surface(self.copy, palette["surface"], hover=palette["active"])
        surface(self.button, palette["primary"], hover=palette["primary_hover"])
        layout.addWidget(self.output, 1)
        actions = QHBoxLayout()
        actions.addWidget(self.status, 1)
        actions.addWidget(self.copy)
        actions.addWidget(self.button)
        layout.addLayout(actions)
        size = self.config.get("FONT_SIZE") or 17
        self.setStyleSheet(f"""
            QTextBrowser {{ color: {palette['text']}; background: transparent;
                border: 1px solid transparent; padding: 8px; font-size: {size}px; }}
            QLabel {{ color: {palette['muted']}; font-size: 12px; }}
            QPushButton {{ background: transparent; border: none; color: {palette['primary']};
                padding: 7px 16px; }}
            QPushButton:disabled {{ color: {palette['muted']}; }}
            QPushButton#liveAction {{ color: white; }}
        """)
        self.setWindowOpacity(self.config.get("WINDOW_OPACITY", 100)/100)
        self.resize(470, 206)
        if screen:
            area = screen.availableGeometry()
            target = rect.translated(screen.geometry().topLeft())
            for y in (area.bottom() - 253, area.top() + 50):
                self.move(area.center().x() - 235, y)
                if not target.intersects(self.geometry().adjusted(-12, -45, 12, 12)):
                    break
        self.timer = QTimer(self)
        self.timer.setInterval(self.config.get("LIVE_INTERVAL", 1500))
        self.timer.timeout.connect(self.sample)
        self.button.clicked.connect(self.toggle)
        self.closed = False
        QGuiApplication.instance().screenRemoved.connect(self.screen_removed)
        self.hover = QTimer(self)
        self.hover.setInterval(90)
        self.hover.timeout.connect(self.track_cursor)
        self.anchor = None
        self.stable_since = 0
        self.started_at = 0
        self.pending = None
        self.poll = QTimer(self)
        self.poll.setInterval(40)
        self.poll.timeout.connect(self._collect_frame)
        self.cancel = threading.Event()
        self.busy = False
        self.frame = None
        self.source = ""

    def screen_removed(self, screen):
        if self.monitor is screen:
            self.close()

    def toggle(self):
        if self.closed:
            return
        if self.timer.isActive():
            self.pause()
            self.button.setText("继续")
        else:
            self.cancel = threading.Event()
            self.frame, self.source = None, ""
            self.copy.setEnabled(False)
            self.output.clear()
            self.status.setText("等待识别")
            self.button.setText("暂停")
            self.timer.start()
            if self.region is None:
                self.hover.start()
                self.track_cursor()
            else:
                self.sample()

    def pause(self):
        self.timer.stop()
        self.hover.stop()
        self.cancel.set()
        self.anchor = None
        self.frame = None
        self.status.setText("已暂停")

    def track_cursor(self):
        if self.closed or self.cancel.is_set():
            return
        pos = QCursor.pos()
        if self.anchor is None or (pos - self.anchor).manhattanLength() > 12:
            self.anchor = pos
            self.stable_since = time.monotonic()
            self.cancel.set()
            self.cancel = threading.Event()
            self.frame, self.source = None, ""
            self.status.setText("鼠标停稳后识别" if not self.copy.isEnabled() else "移动中 · 保留上次结果")
        elif self.frame is None and time.monotonic() - self.started_at >= self.timer.interval()/1000:
            self.sample()

    def sample(self):
        if self.closed or self.busy or self.cancel.is_set():
            return
        screen, rect = self.monitor, self.region
        if rect is None:
            if self.anchor is None or time.monotonic() - self.stable_since < .35:
                return
            pos = QCursor.pos()
            if (pos - self.anchor).manhattanLength() > 12:
                return
            screen = QGuiApplication.screenAt(pos)
            if screen is None:
                return
            point = pos - screen.geometry().topLeft()
            rect = QRect(point.x()-210, point.y()-44, 420, 88)
        if screen not in QGuiApplication.screens():
            self.close()
            return
        bounds = screen.geometry()
        rect = rect.intersected(QRect(0, 0, bounds.width(), bounds.height()))
        if rect.isEmpty() or self.frameGeometry().intersects(rect.translated(bounds.topLeft())):
            self.status.setText("识别区域被遮挡，请移开窗口或鼠标")
            self.frame = None
            return
        image = screen.grabWindow(0, *rect.getRect()).toImage()
        if image.isNull():
            self.status.setText("无法读取屏幕")
            return
        if image == self.frame:
            return
        self.started_at = time.monotonic()
        self.status.setText("正在识别…")
        self.frame = image
        self.busy = True
        self.pending = Future()
        threading.Thread(target=_process_frame, name="live-ocr", daemon=True,
                         args=(self.pending, image, self.cancel, self.source, self.engine, self.config)).start()
        self.poll.start()

    def _collect_frame(self):
        if self.pending is None or not self.pending.done():
            return
        result, self.pending = self.pending, None
        self.poll.stop()
        self.receive(*result.result())

    def receive(self, cancel, source, output):
        self.busy = False
        if (cancel.is_set() or cancel is not self.cancel or
                (self.anchor is not None and (QCursor.pos()-self.anchor).manhattanLength() > 12)):
            self.frame = None
            return
        self.source = source
        if output:
            self.output.setPlainText(output)
        self.copy.setEnabled(bool(source))
        self.status.setText("实时 · " + self.engine.upper() if source else "等待画面变化")

    def closeEvent(self, event):
        # 仅收起工具窗，避免进入 QDialog 的默认关闭流程。
        event.ignore()
        self.stop()

    def reject(self):
        self.stop()

    def stop(self):
        if self.closed:
            return
        self.closed = True
        logger.info("实时翻译关闭，模式=%s，处理中=%s", "跟随" if self.region is None else "区域", self.busy)
        self.pause()
        self.poll.stop()
        self.pending = None
        self.busy = False
        self.source = ""
        self.output.clear()
        self.hide()
        logger.info("实时翻译已停止，窗口已隐藏")
