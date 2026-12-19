"""Compact presentation of the main window's existing translation session."""
from html import escape
import math
import re

from PySide6.QtCore import QEvent, QPoint, QRectF, Qt, QTimer, QVariantAnimation, QEasingCurve
from PySide6.QtGui import QColor, QKeySequence, QPainter, QPalette
from PySide6.QtWidgets import (
    QApplication, QFrame, QGraphicsDropShadowEffect, QGraphicsOpacityEffect,
    QHBoxLayout, QPushButton, QTextEdit, QWidget,
)
from ui.loading import Runner, draw_runner
from ui.corners import RoundedMenu, surface
from ui.ui_main_window import _tool_icon, SpeechButton

_TEXT_INSET = 19
_SCROLL_INSET = 8


class _TextVeil(QWidget):
    """Fade in the laid-out text without nesting graphics effects inside the shadow."""
    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), self.tint)
        if self.ink.alpha():
            draw_runner(painter, QRectF((self.width() - 84) / 2, 0, 84, 36), self.ink)
        painter.end()


class MinimalPanel(QWidget):
    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.config = {}
        self.results = {}
        self.source = ""
        self.editing = True
        self.loading = self.keyboard = self.compare = False
        self.engine = "doubao"
        self.auto_hide = QTimer(self, singleShot=True)
        self.auto_hide.timeout.connect(self.dismiss)
        self.pulse = QTimer(self, interval=40)
        self.feedback = QTimer(self, singleShot=True, interval=1200)
        self.feedback.timeout.connect(lambda: self.copy.setText("复制"))
        self.feedback.timeout.connect(self.refresh_tools)
        self.slide = QVariantAnimation(self, duration=155)
        self.slide.setEasingCurve(QEasingCurve.OutCubic)
        self.slide.valueChanged.connect(self._place_tools)
        self.progress = 0.
        self.bars = []
        self.groups = []
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)
        self.card = QFrame(self)
        shadow = QGraphicsDropShadowEffect(self.card)
        shadow.setBlurRadius(20)
        shadow.setOffset(0, 4)
        shadow.setColor(QColor(7, 16, 38, 46))
        self.card.setGraphicsEffect(shadow)
        self.body = QTextEdit(self.card)
        self.body.setAcceptRichText(False)
        self.body.setFrameShape(QFrame.NoFrame)
        # Keep the text column symmetric while placing the scrollbar nearer the edge.
        self.body.setViewportMargins(0, 0, _TEXT_INSET - _SCROLL_INSET, 0)
        self.body.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.body.document().setDocumentMargin(0)
        self.body.setPlaceholderText("输入或粘贴文字，按 Enter 翻译")
        self.body.installEventFilter(self)
        self.body.viewport().installEventFilter(self)
        self.veil = _TextVeil(self.card)
        self.veil.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.veil.hide()
        self.expand = QVariantAnimation(self, duration=270)
        self.expand.setStartValue(0.)
        self.expand.setEndValue(1.)
        self.expand.valueChanged.connect(self._expand_frame)
        self.expand.finished.connect(self.refresh_tools)
        self.runner = Runner(self.card)
        self.pulse.timeout.connect(self.runner.update)

        def bar():
            widget = QWidget(self)
            effect = QGraphicsOpacityEffect(widget)
            widget.setGraphicsEffect(effect)
            self.bars.append(widget)
            row = QHBoxLayout(widget)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(4)
            return row

        def group(row):
            box = QFrame()
            self.groups.append(box)
            inner = QHBoxLayout(box)
            inner.setContentsMargins(4, 3, 4, 3)
            inner.setSpacing(1)
            row.addWidget(box)
            return inner

        def button(row, text, slot, check=False):
            b = QPushButton(text)
            b.setFixedHeight(28)
            b.setCursor(Qt.PointingHandCursor)
            b.setCheckable(check)
            b.clicked.connect(slot)
            row.addWidget(b)
            return b

        top = bar()
        tabs = group(top)
        self.ai = button(tabs, "AI", lambda: self.choose("doubao"), True)
        self.google = button(tabs, "Google", lambda: self.choose("google"), True)
        self.back = button(tabs, "返回译文", self.show_result)
        self.settings = button(tabs, "设置", host.show_settings)
        top.addStretch()
        actions = group(top)
        self.pin = button(actions, "", self.refresh_tools, True)
        self.more = button(actions, "", self.open_menu)
        self.close_btn = button(actions, "", host._dismiss_window)
        bottom = bar()
        self.original = button(group(bottom), "原文", self.render, True)
        bottom.addStretch()
        actions = group(bottom)
        self.speak = SpeechButton(compact=True)
        self.speak.setText("朗读")
        self.speak.clicked.connect(host.play_audio)
        actions.addWidget(self.speak)
        self.copy = button(actions, "复制", self.copy_text)
        self.copy.setFixedWidth(60)  # Keep the group still during “已复制” feedback.
        self.submit = button(actions, "翻译  ↵", self.translate)
        self.original.setToolTip("展开或收起原文")
        self.menu = RoundedMenu(self)
        self.menu.addAction("手动输入", self.edit)
        self.compare_action = self.menu.addAction("双译文对照")
        self.compare_action.setCheckable(True)
        self.compare_action.triggered.connect(self.toggle_compare)
        self.menu.addAction("重新翻译", self.retry)
        self.menu.addAction("截图翻译", lambda: host.start_snipping())
        self.menu.addSeparator()
        self.menu.addAction("设置", host.show_settings)
        self.menu.aboutToHide.connect(lambda: QTimer.singleShot(0, self, self.refresh_tools))
        self._place_tools(0.)

    def configure(self, config, colors):
        self.config = config
        self.colors = colors
        self.runner.color = colors["text"]
        self.font_size = config.get("FONT_SIZE") or 18
        self.engine = config.get("MINIMAL_ENGINE", "doubao")
        self.original.setChecked(config.get("MINIMAL_SOURCE", False))
        surface(self.card, colors["surface"], 24, colors["border"])
        for group in self.groups:
            surface(group, colors["surface"], 17, colors["border"])
        self.setStyleSheet(f"""
            QTextEdit {{ background: transparent; border: none; color: {colors['text']};
                font: {self.font_size}px 'Microsoft YaHei UI'; selection-background-color: {colors['primary']}; }}
            QScrollBar:vertical {{ width: 5px; background: transparent; }}
            QScrollBar::handle:vertical {{ background: {colors['border']}; border-radius: 2px; min-height: 20px; }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
            QPushButton {{ border: none; background: transparent; color: {colors['muted']};
                font: 13px 'Microsoft YaHei UI'; padding: 0 9px; }}
            QPushButton:checked, QPushButton:hover, QPushButton:focus {{ color: {colors['ai_accent']}; }}
            QPushButton:disabled {{ color: {colors['border']}; }}
        """)
        for b in self.findChildren(QPushButton):
            surface(b, None, 12, hover=colors["active"], checked=colors["active"], focus=colors["primary"])
        for b, glyph, title in ((self.pin, "\ue718", "固定窗口"), (self.more, "\ue712", "更多"),
                                (self.close_btn, "\ue8bb", "隐藏窗口")):
            b.setFixedWidth(34)
            b.setStyleSheet("padding: 0;")
            _tool_icon(b, glyph, title, colors["muted"])
            b.setToolTip(title)
        self.speak.set_theme(colors)
        palette = self.body.palette()
        palette.setColor(QPalette.PlaceholderText, QColor(colors["muted"]))
        self.body.setPalette(palette)
        self.submit.setStyleSheet(f"color:{colors['ai_accent']};font-weight:600")
        self.copy.setStyleSheet(f"color:{colors['ai_accent']};font-weight:600")
        self.render()

    def begin(self):
        self.editing = self.compare = self.keyboard = False
        self.compare_action.setChecked(False)
        self.original.setChecked(self.config.get("MINIMAL_SOURCE", False))
        self.engine = self.config.get("MINIMAL_ENGINE", "doubao")
        self.feedback.stop()
        self.copy.setText("复制")
        self.body.verticalScrollBar().setValue(0)
        self.setFocus(Qt.OtherFocusReason)

    def receive(self, text, results):
        self.source, self.results = text, results
        if not self.editing:
            self.render()

    def choose(self, engine):
        self.engine = engine
        self.feedback.stop()
        self.copy.setText("复制")
        self.render()

    def toggle_compare(self, checked):
        self.compare = checked
        self.render()

    def open_menu(self):
        self.auto_hide.stop()
        self.menu.popup(self.more.mapToGlobal(QPoint(0, self.more.height())))

    def edit(self):
        self.host.rise.stop()
        if not self.editing:
            self.body.setPlainText(self.source)
        self.editing = True
        self.render()
        self.body.setFocus()
        if self.body.toPlainText() == self.source:
            self.body.selectAll()

    def translate(self):
        text = self.body.toPlainText().strip()
        if text:
            self.host.input_edit.setPlainText(text)
            self.host.on_translate_clicked()

    def retry(self):
        if self.source:
            self.host.input_edit.setPlainText(self.source)
            self.host.on_translate_clicked()

    def show_result(self):
        if self.results:
            self.editing = False
            self.render()

    def copy_text(self):
        if not self.copy.isEnabled() or self.editing:
            return
        QApplication.clipboard().setText(self.results[self.selected])
        self.copy.setText("已复制")
        self.feedback.start()
        self.refresh_tools()

    def render(self):
        if not self.config:
            return
        r = self.results
        edit = self.editing
        self.body.setReadOnly(not edit)
        self.body.setTabChangesFocus(True)
        self.back.setVisible(edit and bool(r))
        self.settings.setVisible(edit)
        self.more.setVisible(not edit)
        self.submit.setVisible(edit)
        self.original.parentWidget().setVisible(not edit)
        self.speak.setVisible(not edit)
        self.copy.setVisible(not edit)
        enabled = {"doubao": r.get("ai_enabled", True), "google": r.get("google_enabled", True)}
        for key, b in (("doubao", self.ai), ("google", self.google)):
            b.setVisible(not edit and enabled[key])
        self.compare_action.setEnabled(all(enabled.values()))
        self.loading = False
        waiting = False
        if edit:
            self.pulse.stop()
        if not edit:
            key = self.engine
            other = "google" if key == "doubao" else "doubao"
            def valid(k):
                return enabled[k] and r.get(k) and not r[k].startswith("❌")
            if not enabled[key] or (not valid(key) and not r.get(key+"_loading") and valid(other)):
                key, other = other, key
            self.selected = key
            self.ai.setChecked(key == "doubao")
            self.google.setChecked(key == "google")
            self.copy.setEnabled(bool(valid(key)))
            self.loading = bool(r.get(key+"_loading"))
            waiting = self.loading and not valid(key)
            if waiting:
                self.body.clear()
                if self.isVisible() and not self.pulse.isActive():
                    self.pulse.start()
            else:
                self.pulse.stop()
                muted = self.colors["muted"]
                def paragraph(text, size, color):
                    value = escape(text).replace("\n", "<br>")
                    return f'<p style="margin:0;line-height:140%;font-size:{size}px;color:{color}">{value}</p>'
                html = ""
                word = re.fullmatch(r"[a-zA-Z'-]{1,36}", self.source)
                self.original.parentWidget().setVisible(not word)
                if word:
                    html += paragraph(self.source + "   " + (r.get("phonetic") or ""), 16, muted)
                elif self.original.isChecked():
                    html += paragraph(self.source, 14, muted)
                text = r.get(key) or r.get("doubao_error") or "未收到译文，请从更多菜单重试"
                if key == "doubao":
                    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
                html += paragraph(text, self.font_size, self.colors["text"])
                if self.compare and enabled[other] and (valid(other) or not r.get(other+"_loading")):
                    html += paragraph("Google" if other == "google" else "AI", 13, muted)
                    alternate = r.get(other) or "未收到译文"
                    html += paragraph(alternate, self.font_size, self.colors["text"])
                scroll = self.body.verticalScrollBar()
                pos = scroll.value()
                self.body.setHtml(html)
                scroll.setValue(pos)
        reveal = self.runner.isVisible() and not waiting and not edit
        if waiting or edit:
            self.expand.stop()
            self.body.clearMask()
            self.veil.hide()
        self.body.setVisible(not waiting)
        self.runner.setVisible(waiting)
        for bar in self.bars:
            bar.setVisible(not waiting)
        self.fit()
        if reveal:
            self._expand_frame(0.)
            self.expand.start()
        self.refresh_tools()

    def fit(self):
        if self.isHidden():
            return
        screen = self.host.screen().availableGeometry()
        width = 398
        if not self.editing:
            if len(self.source) > 180:
                width = 530
            elif len(self.source) <= 22 and not self.compare and not self.original.isChecked():
                width = 308
        width = self.config.get("WINDOW_WIDTH") or width
        width = min(width, screen.width()-28)
        self.host.setFixedWidth(width+24)
        self.body.document().setTextWidth(width - 2 * _TEXT_INSET - 7)
        waiting = not self.runner.isHidden()
        height = 76 if self.editing else max(30, math.ceil(self.body.document().size().height())+3)
        if waiting:
            height = 30
        height = min(height, max(80, int(screen.height()*.6)))
        self.setFixedHeight(height+112)
        # Lay out at final width once so the lines never rewrap during expansion.
        self.body.setGeometry(_TEXT_INSET, 14, width - _TEXT_INSET - _SCROLL_INSET, height)
        self.runner.setGeometry((min(116, width) - 84) // 2, 11, 84, 36)
        if waiting:
            self.card.setGeometry(max(0, (width - 116) // 2), 42, min(116, width), 58)
        else:
            self._expand_frame(self.expand.currentValue() if self.expand.state() == QVariantAnimation.Running else 1.)
        self.host.layout().activate()
        self.host.resize(width+24, self.height()+24)
        self._place_tools(self.progress)
        if self.host.isVisible():
            self.host._ensure_visible_on_screen()

    def _expand_frame(self, t):
        width = self.body.width() + _TEXT_INSET + _SCROLL_INSET
        inset = round(max(0, width - 116) * .5 * (1 - t) ** 3)
        height = 58 + round((self.body.height() - 30) * (1 - (1 - t) ** 3))
        self.card.setGeometry(inset, 42, width - 2 * inset, height)
        self.body.move(_TEXT_INSET - inset, 14)
        if t < 1:
            self.veil.tint = QColor(self.colors["surface"])
            self.veil.tint.setAlphaF(min(1., (1 - t) / .55))
            self.veil.ink = QColor(self.colors["text"])
            self.veil.ink.setAlphaF(max(0., 1 - t / .55))
            self.veil.setGeometry(self.card.rect().adjusted(7, 11, -7, -11))
            self.body.setMask(self.veil.geometry().translated(-self.body.pos()))
            self.veil.show()
            self.veil.update()
        else:
            self.body.clearMask()
            self.veil.hide()

    def _place_tools(self, progress):
        self.progress = progress
        self.update()
        for i, bar in enumerate(self.bars):
            bar.graphicsEffect().setOpacity(progress)
            bar.setAttribute(Qt.WA_TransparentForMouseEvents, progress < .1)
            y = self.height()-34 if i else 0
            bar.setGeometry(0, y + round((1-progress)*(5 if not i else -5)), self.width(), 34)

    def paintEvent(self, event):
        # Windows treats zero-alpha pixels between the floating bars as click-through.
        if self.progress > 0:
            painter = QPainter(self)
            painter.fillRect(self.rect(), QColor(0, 0, 0, 1))
            painter.end()

    def refresh_tools(self):
        if not self.runner.isHidden() or self.expand.state() == QVariantAnimation.Running:
            self.auto_hide.stop()
            self.slide.stop()
            self.slide.setEndValue(0.)
            self._place_tools(0.)
            return
        visible = (self.editing or self.underMouse() or self.keyboard or self.pin.isChecked()
                   or self.menu.isVisible() or self.feedback.isActive() or self.host.is_playing_tts
                   or not self.config.get("MINIMAL_HOVER", True))
        end = float(visible)
        if self.slide.endValue() != end:
            self.slide.stop()
            self.slide.setStartValue(self.progress)
            self.slide.setEndValue(end)
            self.slide.start()
        self.auto_hide.stop()
        timeout = self.config.get("MINIMAL_TIMEOUT", 0)
        if timeout and self.isVisible() and not self.busy() and not self.underMouse():
            self.auto_hide.start(timeout*1000)

    def busy(self):
        return (self.editing or self.pin.isChecked() or self.menu.isVisible() or self.loading
                or self.host.is_playing_tts or self.host._settings_dialog is not None)

    def dismiss(self):
        if not self.busy() and not self.underMouse():
            self.host._dismiss_window()

    def showEvent(self, event):
        super().showEvent(event)
        self.render()

    def hideEvent(self, event):
        self.expand.stop()
        self.body.clearMask()
        self.veil.hide()
        self.auto_hide.stop()
        self.pulse.stop()
        self.keyboard = False
        self.slide.stop()
        self.slide.setEndValue(0.)
        self._place_tools(0.)
        super().hideEvent(event)

    def enterEvent(self, event):
        self.refresh_tools()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.keyboard = False
        self.refresh_tools()
        super().leaveEvent(event)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.MouseButtonDblClick and event.button() == Qt.LeftButton:
            if not self.editing and self.config.get("MINIMAL_COPY", True) and self.copy.isEnabled():
                self.copy_text()
                return True
        if event.type() == QEvent.KeyPress and self.editing:
            if event.matches(QKeySequence.Paste) and QApplication.clipboard().mimeData().hasImage():
                return self.host.paste_image()
            if event.key() in (Qt.Key_Return, Qt.Key_Enter) and not event.modifiers() & Qt.ShiftModifier:
                self.translate()
                return True
        return super().eventFilter(obj, event)
