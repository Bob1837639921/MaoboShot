import math

from PySide6.QtWidgets import (
    QAbstractScrollArea,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QTextEdit,
    QVBoxLayout,
)
from PySide6.QtCore import QEasingCurve, QEvent, QPropertyAnimation, Qt, QSize, QPointF, QRectF, QTimer
from PySide6.QtGui import QPen, QPainterPath
from PySide6.QtGui import QGradient, QLinearGradient, QColor, QFont, QFontDatabase, QIcon, QPainter, QPalette, QPixmap
from ui.corners import surface as paint_surface, WINDOW, PANEL
from ui.loading import draw_runner
from ui.theme import normalize_theme, theme_palette


def _tool_icon(button, glyph, label, color):
    """Use native Windows symbols when present and readable text on other systems."""
    button.setAccessibleName(label)
    family = next((f for f in ("Segoe Fluent Icons", "Segoe MDL2 Assets")
                   if f in QFontDatabase.families()), None)
    if not family:
        button.setText(label)
        button.setFixedWidth(44)
        return
    pixmap = QPixmap(40, 40)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    font = QFont(family)
    font.setPixelSize(30)
    painter.setFont(font)
    painter.setPen(QColor(color))
    painter.drawText(pixmap.rect(), Qt.AlignCenter, glyph)
    painter.end()
    pixmap.setDevicePixelRatio(2)
    button.setIcon(QIcon(pixmap))
    button.setIconSize(QSize(20, 20))


def _snip_icon(color):
    pixmap = QPixmap(60, 60)
    pixmap.fill(Qt.transparent)
    pixmap.setDevicePixelRatio(3)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(QPen(QColor(color), 1.25, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    painter.translate(10, 10)
    corner = QPainterPath(QPointF(-7, -3))
    corner.lineTo(-7, -5)
    corner.quadTo(-7, -7, -5, -7)
    corner.lineTo(-3, -7)
    for _ in range(4):
        painter.drawPath(corner)
        painter.rotate(90)
    painter.drawEllipse(QPointF(0, 0), 3, 3)
    painter.end()
    return QIcon(pixmap)


class HeaderHint(QLabel):
    """One non-interactive label, anchored below the hovered header tool."""

    def __init__(self, parent, *buttons):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAlignment(Qt.AlignCenter)
        self.hide()
        self.anchor = None
        self.delay = QTimer(self, singleShot=True, interval=260)
        self.delay.timeout.connect(self._reveal)
        for button in buttons:
            button.installEventFilter(self)

    def eventFilter(self, button, event):
        kind = event.type()
        if kind == QEvent.ToolTip:
            return True
        if kind == QEvent.Enter and button.isEnabled():
            self.hide()
            self.anchor = button
            self.delay.start()
        elif button is self.anchor and kind in (QEvent.Leave, QEvent.Hide, QEvent.MouseButtonPress):
            self.delay.stop()
            self.anchor = None
            self.hide()
        return False

    def _reveal(self):
        button = self.anchor
        if button is None or not button.isVisible() or not button.isEnabled():
            return
        self.setText(button.toolTip())
        self.adjustSize()
        center = button.mapTo(self.parentWidget(), button.rect().center())
        x = min(center.x() - self.width() // 2, self.parentWidget().width() - self.width() - 8)
        self.move(max(8, x), center.y() + button.height() // 2 + 6)
        self.raise_()
        self.show()


class TranslateButton(QPushButton):
    def __init__(self):
        super().__init__("翻译")
        self.busy = False
        self.phase = 0
        self.timer = QTimer(self, interval=40)
        self.timer.timeout.connect(self._tick)

    def set_busy(self, busy):
        if self.busy == busy:
            return
        self.busy = busy
        self.phase = 0
        self.setText("翻译中" if busy else "翻译")
        if busy and self.isVisible():
            self.timer.start()
        else:
            self.timer.stop()
        self.update()

    def showEvent(self, event):
        super().showEvent(event)
        if self.busy:
            self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def _tick(self):
        self.phase = (self.phase + 1) % 30
        self.update()

    def paintEvent(self, event):
        if not self.busy:
            return super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        draw_runner(p, QRectF(self.rect()).adjusted(2, 3, -2, -3), Qt.white)
        p.end()


class ResultLabel(QLabel):
    """Use the translate button's animation clock until this engine returns text."""

    def __init__(self, button):
        super().__init__()
        self.button = button
        self.waiting = False
        self.accent = QColor()
        button.timer.timeout.connect(self._advance)

    def _advance(self):
        if self.waiting and self.isVisible():
            self.update()

    def set_result(self, html, *, waiting=False, retrying=False):
        if waiting != self.waiting:
            self.waiting = waiting
            self.setMinimumHeight(22 if waiting else 0)
            self.update()
        self.setAccessibleDescription(("正在重试" if retrying else "翻译中") if waiting else "")
        self.setText(html)

    def paintEvent(self, event):
        if not self.waiting:
            return super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(self.accent)
        for i in range(3):
            progress = (self.button.phase - 4 * i) % 30
            lift = math.sin(math.pi * progress / 12) ** 2 if progress < 12 else 0
            p.setOpacity(.4 + .55 * lift)
            p.drawEllipse(QPointF(4 + 10 * i, self.height() / 2 + 1 - 4 * lift), 2.6, 2.6)
        p.end()


class SpeechButton(QPushButton):
    labels = {"preparing": "准备中", "connecting": "连接中", "synthesizing": "合成中",
              "playing": "朗读中", "error": "出错了"}

    def __init__(self, *, compact=False):
        super().__init__("朗读原文")
        self.compact = compact
        self.phase = 0
        self.status = "reset"
        self.timer = QTimer(self)
        self.timer.setInterval(50)
        self.timer.timeout.connect(self._tick)
        self.setFixedHeight(28 if compact else 32)
        self.setIconSize(QSize(18, 18))
        self.setFixedWidth(78 if compact else 112)

    def set_theme(self, colors):
        self.colors = colors
        self.setStyleSheet(f"background: transparent; border: none; padding: 0 8px;"
                           f"color: {colors['text']}; font-size: 13px; font-weight: 500;")
        self.set_status(self.status)

    def set_status(self, status):
        self.status = status
        active = status != "reset"
        if self.compact:
            # Playback draws a full-width waveform, status and stop control.
            self.setFixedWidth(112 if active else 78)
        accent = self.colors["ai_accent"]
        paint_surface(self, self.colors["active"] if active else None, 16,
                      hover=self.colors["settings_hover"], focus=accent)
        self.setToolTip("点击停止朗读" if active else self.text())
        self.setAccessibleName("停止朗读" if active else "")
        if active:
            self.setText(self.labels[status])
        if active and self.isVisible():
            self.timer.start()
        else:
            self.timer.stop()
        if not active:
            self._speaker_icon()

    def setText(self, text):
        if self.status == "reset":
            self.setToolTip(text)
            text = text.split(" · ", 1)[0]
        super().setText(text)

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        if self.status != "reset":
            self.timer.start()

    def _tick(self):
        self.phase = (self.phase + 1) % 24
        self.update()

    def _speaker_icon(self):
        icon = QPixmap(54, 54)
        icon.fill(Qt.transparent)
        p = QPainter(icon)
        p.scale(3, 3)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(QColor(self.colors["muted"]), 1.55, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        path = QPainterPath(QPointF(2, 6.4))
        for x, y in ((5, 6.4), (9, 3), (9, 15), (5, 11.6), (2, 11.6)):
            path.lineTo(x, y)
        path.closeSubpath()
        path.moveTo(12, 6.4)
        path.quadTo(14, 9, 12, 11.6)
        path.moveTo(14.6, 4.2)
        path.quadTo(18.2, 9, 14.6, 13.8)
        p.drawPath(path)
        p.end()
        icon.setDevicePixelRatio(3)
        self.setIcon(QIcon(icon))

    def paintEvent(self, event):
        if self.status == "reset":
            return super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.translate((self.width() - 112) / 2, self.height() / 2)
        ink = QColor(self.colors["ai_accent"])
        p.setPen(QPen(ink, 2, Qt.SolidLine, Qt.RoundCap))
        phase = self.phase * math.tau / 24
        if self.status == "playing":
            for i, amplitude in enumerate((3, 6, 8, 5, 3)):
                h = 1.2 + (amplitude - 1.2) * (.65 + .35 * math.sin(phase * 2 - i * 1.4))
                p.drawLine(QPointF(12 + i*3.5, -h), QPointF(12 + i*3.5, h))
        else:
            draw_runner(p, QRectF(1, -10, 34, 20), ink)
        p.setPen(QColor(self.colors["text"]))
        p.drawText(QRectF(31, -15, 45, 30), Qt.AlignCenter, self.text())
        p.setPen(Qt.NoPen)
        p.setBrush(ink)
        p.setOpacity(.28)
        p.drawRect(QRectF(81, -7, 1, 14))
        p.setOpacity(1)
        p.setBrush(QColor(self.colors["danger"]) if self.underMouse() else ink)
        p.drawRoundedRect(QRectF(91, -5, 10, 10), 2.5, 2.5)
        p.end()


class Ui_FloatingWindow:
    def setupUi(self, window):
        window.main_layout = QVBoxLayout()
        window.main_layout.setContentsMargins(12, 12, 12, 12)

        window.container = QFrame()
        window.container.setObjectName("container")

        shadow = QGraphicsDropShadowEffect(window)
        shadow.setBlurRadius(34)
        shadow.setXOffset(0)
        shadow.setYOffset(8)
        shadow.setColor(QColor(0, 0, 0, 85))
        window.container.setGraphicsEffect(shadow)

        window.content_layout = QVBoxLayout()
        window.content_layout.setContentsMargins(16, 14, 16, 16)
        window.content_layout.setSpacing(10)

        window.header_layout = QHBoxLayout()
        window.header_layout.setContentsMargins(0, 0, 0, 2)
        window.header_layout.setSpacing(8)

        window.brand_mark = QLabel("M")
        window.brand_mark.setAlignment(Qt.AlignCenter)
        window.brand_mark.setObjectName("brandMark")
        window.brand_mark.setFixedSize(28, 28)

        window.title_label = QLabel("ManboShot")
        window.status_label = QLabel()
        window.status_label.setObjectName("statusLabel")

        window.settings_btn = QPushButton()
        window.settings_btn.setObjectName("headerToolButton")
        window.settings_btn.setFixedSize(28, 28)
        window.settings_btn.setToolTip("设置")
        window.settings_btn.setCursor(Qt.PointingHandCursor)
        window.settings_btn.clicked.connect(window.show_settings)

        window.close_btn = QPushButton()
        window.close_btn.setObjectName("closeButton")
        window.close_btn.setFixedSize(28, 28)
        window.close_btn.setToolTip("隐藏窗口")
        window.close_btn.setCursor(Qt.PointingHandCursor)
        from utils.desktop import WINDOWS
        if WINDOWS:
            window.close_btn.clicked.connect(window.hide)
        else:
            from PySide6.QtWidgets import QApplication
            window.close_btn.setToolTip("退出")
            window.close_btn.clicked.connect(QApplication.quit)

        window.snip_btn = QPushButton()
        window.snip_btn.setObjectName("headerToolButton")
        window.snip_btn.setFixedSize(28, 28)
        window.snip_btn.setIconSize(QSize(20, 20))
        window.snip_btn.setAccessibleName("截图翻译")
        window.snip_btn.setToolTip("截图翻译")
        window.snip_btn.setCursor(Qt.PointingHandCursor)
        window.snip_btn.clicked.connect(window.start_snipping)
        window.snip_btn.setEnabled(hasattr(window, "snipper"))
        window.header_layout.addWidget(window.brand_mark)
        window.header_layout.addWidget(window.title_label)
        window.header_layout.addStretch()
        window.header_layout.addWidget(window.status_label)
        window.header_layout.addWidget(window.snip_btn)
        window.header_layout.addWidget(window.settings_btn)
        window.header_layout.addWidget(window.close_btn)

        window.input_edit = QTextEdit()
        window.input_edit.setObjectName("translationInput")
        window.input_edit.setPlaceholderText("输入或粘贴需要翻译的内容")
        window.input_edit.setAcceptRichText(False)
        window.setFocusProxy(window.input_edit)
        window.input_edit.setMinimumHeight(72)
        window.input_edit.setMaximumHeight(120)

        window.toolbar_layout = QHBoxLayout()
        window.toolbar_layout.setContentsMargins(0, 0, 0, 2)
        window.toolbar_layout.setSpacing(8)

        window.mode_label = QLabel("自动识别语言")
        window.mode_label.setObjectName("modeLabel")

        window.translate_btn = TranslateButton()
        window.translate_btn.setObjectName("translateButton")
        window.translate_btn.setFixedSize(96, 34)
        window.translate_btn.setCursor(Qt.PointingHandCursor)
        window.translate_btn.clicked.connect(window.on_translate_clicked)

        window.toolbar_layout.addWidget(window.mode_label)
        window.toolbar_layout.addStretch()
        window.toolbar_layout.addWidget(window.translate_btn)

        window.ocr_panel = QFrame()
        window.ocr_panel.setObjectName("ocrPanel")
        ocr_layout = QVBoxLayout(window.ocr_panel)
        ocr_layout.setContentsMargins(16, 15, 16, 15)
        ocr_layout.setSpacing(7)

        ocr_header = QHBoxLayout()
        ocr_header.setContentsMargins(0, 0, 0, 0)
        ocr_header.setSpacing(8)

        window.ocr_status_dot = QLabel("●")
        window.ocr_status_dot.setObjectName("ocrStatusDot")
        window.ocr_status_dot.setFixedWidth(10)
        window.ocr_status_title = QLabel("正在识别截图")
        window.ocr_status_title.setObjectName("ocrStatusTitle")

        window.ocr_retry_btn = QPushButton("重新截图")
        window.ocr_retry_btn.setObjectName("ocrRetryButton")
        window.ocr_retry_btn.setFixedSize(72, 28)
        window.ocr_retry_btn.setCursor(Qt.PointingHandCursor)
        window.ocr_retry_btn.clicked.connect(window.start_snipping)

        ocr_header.addWidget(window.ocr_status_dot)
        ocr_header.addWidget(window.ocr_status_title)
        ocr_header.addStretch()
        ocr_header.addWidget(window.ocr_retry_btn)

        window.ocr_status_desc = QLabel("正在提取文字并恢复排版")
        window.ocr_status_desc.setObjectName("ocrStatusDescription")
        window.ocr_progress = QProgressBar()
        window.ocr_progress.setObjectName("ocrProgress")
        window.ocr_progress.setRange(0, 0)
        window.ocr_progress.setTextVisible(False)
        window.ocr_progress.setFixedHeight(4)

        ocr_layout.addLayout(ocr_header)
        ocr_layout.addWidget(window.ocr_status_desc)
        ocr_layout.addSpacing(2)
        ocr_layout.addWidget(window.ocr_progress)
        window.ocr_panel.hide()

        window.main_scroll = QScrollArea()
        window.main_scroll.setWidgetResizable(True)
        window.main_scroll.setFrameShape(QFrame.Shape.NoFrame)
        window.main_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        window.main_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        window.main_scroll.setSizeAdjustPolicy(QAbstractScrollArea.AdjustToContents)
        window.main_scroll.setAttribute(Qt.WA_TranslucentBackground)

        window.scroll_content = QFrame()
        window.scroll_content.setObjectName("scrollContent")
        window.scroll_layout = QVBoxLayout(window.scroll_content)
        window.scroll_layout.setContentsMargins(0, 4, 0, 4)
        window.scroll_layout.setSpacing(10)

        def create_result_card(object_name, title, copy_callback):
            card = QFrame()
            card.setObjectName(object_name)
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(13, 11, 13, 13)
            card_layout.setSpacing(8)

            header = QHBoxLayout()
            header.setContentsMargins(0, 0, 0, 0)
            header.setSpacing(7)

            title_label = QLabel(title)
            title_label.setObjectName(f"{object_name}Title")

            copy_button = QPushButton("复制")
            copy_button.setObjectName("copyButton")
            copy_button.setFixedSize(58, 28)
            copy_button.setToolTip(f"复制{title}结果")
            copy_button.setCursor(Qt.PointingHandCursor)
            copy_button.setEnabled(False)
            copy_button.clicked.connect(copy_callback)

            header.addWidget(title_label)
            header.addStretch()
            header.addWidget(copy_button)

            result_label = ResultLabel(window.translate_btn)
            result_label.setObjectName("resultText")
            result_label.setWordWrap(True)
            result_label.setTextFormat(Qt.RichText)
            result_label.setOpenExternalLinks(True)
            result_label.setTextInteractionFlags(
                Qt.TextSelectableByMouse | Qt.LinksAccessibleByMouse
            )

            fold = QPushButton("收起")
            fold.setObjectName("foldButton")
            fold.setFixedSize(54, 28)
            fold.setCheckable(True)
            fold.setCursor(Qt.PointingHandCursor)
            fold.setFocusPolicy(Qt.NoFocus)

            def toggle(collapsed):
                result_label.setHidden(collapsed)
                fold.setText("展开" if collapsed else "收起")
                if window.main_scroll.isHidden():
                    return
                # 同步收放结果区和外窗，避免旧窗口的剩余高度把上方控件挤下去。
                window._layout_settle_timer.stop()
                window._settle_window_layout()

            fold.toggled.connect(toggle)
            header.insertWidget(2, fold)
            card_layout.addLayout(header)
            card_layout.addWidget(result_label)
            return card, title_label, result_label, copy_button, header

        (
            window.ai_card,
            window.ai_title_lbl,
            window.ai_result_lbl,
            window.ai_copy_btn,
            ai_header,
        ) = create_result_card("aiCard", "AI 翻译", lambda: window.copy_result("ai"))

        window.ai_retry_btn = QPushButton("重试")
        window.ai_retry_btn.setObjectName("retryButton")
        window.ai_retry_btn.setFixedSize(48, 26)
        window.ai_retry_btn.setToolTip("重新请求 AI 翻译")
        window.ai_retry_btn.setCursor(Qt.PointingHandCursor)
        window.ai_retry_btn.clicked.connect(window.retry_ai_translation)
        window.ai_retry_btn.hide()
        ai_header.insertWidget(ai_header.count() - 1, window.ai_retry_btn)

        (
            window.google_card,
            window.google_title_lbl,
            window.google_result_lbl,
            window.google_copy_btn,
            _google_header,
        ) = create_result_card(
            "googleCard", "Google 翻译", lambda: window.copy_result("google")
        )

        window.scroll_layout.addWidget(window.ai_card)
        window.scroll_layout.addWidget(window.google_card)
        window.main_scroll.setWidget(window.scroll_content)

        window.play_btn = SpeechButton()
        window.play_btn.setObjectName("playButton")
        window.play_btn.setCursor(Qt.PointingHandCursor)
        window.play_btn.clicked.connect(window.play_audio)

        window.content_layout.addLayout(window.header_layout)
        window.content_layout.addWidget(window.input_edit)
        window.content_layout.addLayout(window.toolbar_layout)
        window.content_layout.addWidget(window.ocr_panel)
        window.content_layout.addWidget(window.main_scroll)
        window.toolbar_layout.insertWidget(2, window.play_btn)

        window.container.setLayout(window.content_layout)
        window.header_hint = HeaderHint(window.container, window.snip_btn, window.settings_btn)
        window.main_layout.addWidget(window.container)
        window.setLayout(window.main_layout)

        window.hide_results()
        window.setFixedWidth(540)
        window.adjustSize()

        window.fade_anim = QPropertyAnimation(window, b"windowOpacity")
        window.fade_anim.setDuration(140)
        window.fade_anim.setStartValue(0.0)
        window.fade_anim.setEndValue(1.0)
        window.fade_anim.setEasingCurve(QEasingCurve.OutCubic)


def apply_window_theme(window, theme_name):
    theme_name = normalize_theme(theme_name)
    palette = theme_palette(theme_name).copy()
    if getattr(window, "custom_font_size", 0):
        palette["size"] = window.custom_font_size
    window_bg = palette["window_bg"]
    surface = palette["surface"]
    surface_subtle = palette["surface_subtle"]
    border = palette["border"]
    text = palette["text"]
    muted = palette["muted"]
    primary = palette["primary"]
    primary_hover = palette["primary_hover"]
    primary_pressed = palette["primary_pressed"]
    ai_accent = palette["ai_accent"]
    google_accent = palette["google_accent"]
    danger = palette["danger"]
    shadow_button = palette["active"]
    pad = palette["padding"]
    compact = theme_name == "raycast"
    minimal = theme_name == "apple"
    peach = theme_name == "peach"
    window.content_layout.setContentsMargins(pad, pad - 4, pad, pad)
    window.content_layout.setSpacing(palette["gap"])
    window.scroll_layout.setSpacing(0 if minimal or compact else 10)
    window.input_edit.setFixedHeight({"fluent": 88, "apple": 92, "raycast": 68, "peach": 88}[theme_name])
    window.translate_btn.setFixedSize(96 if not compact else 84, 36 if not compact else 32)
    window.brand_mark.setVisible(not minimal)
    window.brand_mark.setFixedSize(30 if peach else 26, 30 if peach else 26)
    window.snip_btn.setIcon(_snip_icon(muted))
    _tool_icon(window.settings_btn, "\ue713", "设置", muted)
    _tool_icon(window.close_btn, "\ue8bb", window.close_btn.toolTip(), muted)
    window.container.graphicsEffect().setColor(QColor(10, 16, 28, 125 if compact else 60))
    window.container.graphicsEffect().setBlurRadius(22)

    window.html_vars = {
        "card_bg": surface_subtle,
        "bubble_bg": surface,
        "phonetic_bg": shadow_button,
        "phonetic_text": muted,
        "divider": border,
        "ai_title": ai_accent,
        "google_title": google_accent,
        "placeholder": muted,
        "primary": primary,
        "danger": danger,
    }

    background = window_bg
    if theme_name in ("fluent", "peach"):
        background = QLinearGradient(0, 0, 1, 1)
        background.setCoordinateMode(QGradient.ObjectBoundingMode)
        background.setColorAt(0, QColor("#FFF2DF" if peach else "#E4F1FF"))
        if not peach:
            background.setColorAt(.54, QColor("#F0F5FC"))
        background.setColorAt(1, QColor("#FFE9EC" if peach else "#E9E8FC"))
    paint_surface(window.container, background, WINDOW, border)
    paint_surface(window.brand_mark, primary, 11)
    paint_surface(window.ocr_panel, surface, PANEL, border)
    for button in window.container.findChildren(QPushButton):
        if button in (window.translate_btn, window.ai_retry_btn, window.ocr_retry_btn):
            paint_surface(button, primary, hover=primary_hover, pressed=primary_pressed)
        else:
            paint_surface(button, None, hover=shadow_button, focus=primary)
    window.container.setStyleSheet(f"""
        QFrame#container {{ background: transparent; border: 1px solid transparent; }}
        QLabel {{ background: transparent; border: none; color: {text}; }}
        QPushButton {{ font-family: 'Segoe UI', 'Microsoft YaHei UI'; }}
        QToolTip {{ background: {surface}; color: {text}; border: 1px solid {border}; padding: 5px; }}
    """)
    window.brand_mark.setStyleSheet(
        f"color: white; background: transparent;"
        "font: bold 16px 'Segoe UI';"
    )
    window.title_label.setStyleSheet(
        f"color: {text}; font-family: 'Segoe UI'; font-size: {18 if minimal else 16}px; font-weight: 700;"
    )
    window.status_label.setStyleSheet(f"color: {muted}; font-size: 12px;")
    window.header_hint.setStyleSheet(
        f"background: {text}; color: {surface}; border-radius: 8px; padding: 5px 10px; font-size: 12px;"
    )
    tool_style = f"""
        QPushButton {{ border: 0; color: {muted}; background: transparent;
                       padding: 0 5px; font-size: 12px; }}
        QPushButton:hover {{ background: transparent; color: {text}; }}
        QPushButton:focus {{ border: 1px solid transparent; }}
    """
    window.play_btn.set_theme(palette)
    for button in (window.settings_btn, window.close_btn, window.snip_btn):
        button.setStyleSheet(tool_style)
    field = surface_subtle if minimal else surface
    paint_surface(window.input_edit, field, PANEL, field if minimal else border, focus=primary)
    window.input_edit.setStyleSheet(f"""
        QTextEdit {{ background: transparent; color: {text}; border: 1px solid transparent;
            font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: {palette['size']}px; padding: {7 if compact else 10}px;
            selection-background-color: {primary}; selection-color: white; }}
        QTextEdit:focus {{ border-color: transparent; }}
    """)
    field_palette = window.input_edit.palette()
    field_palette.setColor(QPalette.PlaceholderText, QColor(muted))
    window.input_edit.setPalette(field_palette)
    window.mode_label.setStyleSheet(f"color: {muted}; font-size: 12px;")
    window.translate_btn.setStyleSheet(f"""
        QPushButton {{ background: transparent; color: white; border: 0;
            font-size: 14px; font-weight: 600; }}
    """)

    window.ocr_panel.setStyleSheet(
        f"QFrame#ocrPanel {{ background: transparent; border: 1px solid transparent; }}"
    )
    window.ocr_status_dot.setStyleSheet(f"color: {primary}; font-size: 9px;")
    window.ocr_status_title.setStyleSheet(
        f"color: {text}; font-family: 'Segoe UI', 'Microsoft YaHei'; font-size: 14px; font-weight: 700;"
    )
    window.ocr_status_desc.setStyleSheet(
        f"color: {muted}; font-family: 'Segoe UI', 'Microsoft YaHei'; font-size: 12px;"
    )
    window.ocr_progress.setStyleSheet(
        f"""
        QProgressBar#ocrProgress {{ background: {surface_subtle}; border: none; border-radius: 2px; }}
        QProgressBar#ocrProgress::chunk {{ background: {primary}; border-radius: 2px; width: 36px; }}
        """
    )
    window.ocr_retry_btn.setStyleSheet(
        f"""
        QPushButton#ocrRetryButton {{
            background: transparent; color: white; border: none;
            font-size: 11px; font-weight: 700;
        }}
        """
    )

    for card, title, result, copy, accent in (
        (window.ai_card, window.ai_title_lbl, window.ai_result_lbl, window.ai_copy_btn, ai_accent),
        (window.google_card, window.google_title_lbl, window.google_result_lbl, window.google_copy_btn, google_accent),
    ):
        if minimal or compact:
            paint_surface(card, None)
            frame = f"background: transparent; border: none; border-top: 1px solid {border};"
            margins = (2, 9, 2, 10) if compact else (1, 12, 1, 14)
        else:
            fill = surface if not peach or card is window.ai_card else "#FFF9EF"
            paint_surface(card, fill, PANEL, border)
            frame = "background: transparent; border: 1px solid transparent;"
            margins = (15, 8, 14, 14)
        card.setStyleSheet(f"QFrame#{card.objectName()} {{ {frame} }}")
        card.layout().setContentsMargins(*margins)
        card.layout().setSpacing(4 if compact else 6)
        title.setStyleSheet(f"color: {accent}; font-size: 13px; font-weight: 600;")
        result.accent = QColor(accent)
        result.setStyleSheet(
            f"color: {text}; background: transparent; border: none; font-family: 'Segoe UI', 'Microsoft YaHei UI';"
            f"font-size: {palette['size'] + int(minimal and card is window.ai_card)}px;"
            f"selection-background-color: {primary}; selection-color: white;"
        )
        card.findChild(QPushButton, "foldButton").setStyleSheet(tool_style)
        copy.setStyleSheet(tool_style + f"QPushButton:disabled {{ color: {muted}; }}")
    window.ai_retry_btn.setStyleSheet(
        f"""
        QPushButton#retryButton {{
            background: transparent; color: white; border: none;
            font-size: 11px; font-weight: 700;
        }}
        """
    )

    window.main_scroll.setStyleSheet(
        f"""
        QScrollArea {{ background: transparent; border: none; }}
        QFrame#scrollContent {{ background: transparent; border: none; }}
        QScrollBar:vertical {{ border: none; background: transparent; width: 6px; }}
        QScrollBar::handle:vertical {{ background: {border}; min-height: 24px; border-radius: 3px; }}
        QScrollBar::handle:vertical:hover {{ background: {muted}; }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ border: none; background: none; }}
        """
    )
