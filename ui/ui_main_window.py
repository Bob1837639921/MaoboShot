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
from PySide6.QtCore import QEasingCurve, QPropertyAnimation, Qt, QSize
from PySide6.QtGui import QColor, QFont, QFontDatabase, QIcon, QPainter, QPalette, QPixmap
from core.config import load_app_config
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
        window.snip_btn.setFixedHeight(30)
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

        window.translate_btn = QPushButton("翻译")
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

            result_label = QLabel()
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
                window._fit_result_height()
                window._layout_settle_timer.start()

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

        window.play_btn = QPushButton("朗读原文")
        window.play_btn.setObjectName("playButton")
        window.play_btn.setFixedHeight(34)
        window.play_btn.setCursor(Qt.PointingHandCursor)
        window.play_btn.clicked.connect(window.play_audio)

        window.content_layout.addLayout(window.header_layout)
        window.content_layout.addWidget(window.input_edit)
        window.content_layout.addLayout(window.toolbar_layout)
        window.content_layout.addWidget(window.ocr_panel)
        window.content_layout.addWidget(window.main_scroll)
        window.toolbar_layout.insertWidget(2, window.play_btn)

        window.container.setLayout(window.content_layout)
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
    radius, control = palette["radius"], palette["control"]
    pad = palette["padding"]
    compact = theme_name == "raycast"
    minimal = theme_name == "apple"
    peach = theme_name == "peach"
    window.content_layout.setContentsMargins(pad, pad - 4, pad, pad)
    window.content_layout.setSpacing(palette["gap"])
    window.scroll_layout.setSpacing(0 if minimal or compact else 10)
    window.input_edit.setFixedHeight({"fluent": 88, "apple": 92, "raycast": 68, "peach": 88}[theme_name])
    window.translate_btn.setFixedSize(96 if not compact else 84, 36 if not compact else 32)
    window.play_btn.setMaximumWidth(215)
    window.brand_mark.setVisible(not minimal)
    window.brand_mark.setFixedSize(30 if peach else 26, 30 if peach else 26)
    window.snip_btn.setText("截图   " + (load_app_config().get("HOTKEY_SNIP") or ""))
    window.snip_btn.setToolTip("截图翻译")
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

    background = {
        "fluent": "qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #E4F1FF,stop:0.54 #F0F5FC,stop:1 #E9E8FC)",
        "peach": "qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #FFF2DF,stop:1 #FFE9EC)",
    }.get(theme_name, window_bg)
    window.container.setStyleSheet(f"""
        QFrame#container {{ background: {background}; border: 1px solid {border}; border-radius: {radius}px; }}
        QLabel {{ background: transparent; border: none; color: {text}; }}
        QPushButton {{ font-family: 'Segoe UI', 'Microsoft YaHei UI'; }}
        QToolTip {{ background: {surface}; color: {text}; border: 1px solid {border}; padding: 5px; }}
    """)
    window.brand_mark.setStyleSheet(
        f"color: white; background: {primary}; border-radius: {15 if peach else 7}px;"
        "font: bold 16px 'Segoe UI';"
    )
    window.title_label.setStyleSheet(
        f"color: {text}; font-family: 'Segoe UI'; font-size: {18 if minimal else 16}px; font-weight: 700;"
    )
    window.status_label.setStyleSheet(f"color: {muted}; font-size: 12px;")
    tool_style = f"""
        QPushButton {{ border: 0; color: {muted}; background: transparent; border-radius: {min(control, 13)}px;
                       padding: 0 5px; font-size: 12px; }}
        QPushButton:hover {{ background: {shadow_button}; color: {text}; }}
        QPushButton:focus {{ border: 1px solid {primary}; }}
    """
    for button in (window.settings_btn, window.close_btn, window.snip_btn, window.play_btn):
        button.setStyleSheet(tool_style)
    window.snip_btn.setStyleSheet(tool_style + f"QPushButton {{ background: {surface}; padding: 0 10px; }}")
    field = surface_subtle if minimal else surface
    window.input_edit.setStyleSheet(f"""
        QTextEdit {{ background: {field}; color: {text}; border: 1px solid {field if minimal else border};
            border-radius: {control}px; font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: {palette['size']}px; padding: {7 if compact else 10}px;
            selection-background-color: {primary}; selection-color: white; }}
        QTextEdit:focus {{ border-color: {primary}; }}
    """)
    field_palette = window.input_edit.palette()
    field_palette.setColor(QPalette.PlaceholderText, QColor(muted))
    window.input_edit.setPalette(field_palette)
    window.mode_label.setStyleSheet(f"color: {muted}; font-size: 12px;")
    window.translate_btn.setStyleSheet(f"""
        QPushButton {{ background: {primary}; color: white; border: 0; border-radius: {control}px;
            font-size: 14px; font-weight: 600; }}
        QPushButton:hover {{ background: {primary_hover}; }}
        QPushButton:pressed {{ background: {primary_pressed}; }}
    """)

    window.ocr_panel.setStyleSheet(
        f"QFrame#ocrPanel {{ background: {surface}; border: 1px solid {border}; border-radius: 8px; }}"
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
            background: {primary}; color: white; border: none; border-radius: 6px;
            font-size: 11px; font-weight: 700;
        }}
        QPushButton#ocrRetryButton:hover {{ background: {primary_hover}; }}
        """
    )

    for card, title, result, copy, accent in (
        (window.ai_card, window.ai_title_lbl, window.ai_result_lbl, window.ai_copy_btn, ai_accent),
        (window.google_card, window.google_title_lbl, window.google_result_lbl, window.google_copy_btn, google_accent),
    ):
        if minimal or compact:
            frame = f"background: transparent; border: none; border-top: 1px solid {border};"
            margins = (2, 9, 2, 10) if compact else (1, 12, 1, 14)
        else:
            fill = surface if not peach or card is window.ai_card else "#FFF9EF"
            frame = f"background: {fill}; border: 1px solid {border}; border-radius: {control + 3}px;"
            margins = (15, 8, 14, 14)
        card.setStyleSheet(f"QFrame#{card.objectName()} {{ {frame} }}")
        card.layout().setContentsMargins(*margins)
        card.layout().setSpacing(4 if compact else 6)
        title.setStyleSheet(f"color: {accent}; font-size: 13px; font-weight: 600;")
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
            background: {primary}; color: white; border: none;
            border-radius: 5px; font-size: 11px; font-weight: 700;
        }}
        QPushButton#retryButton:hover {{ background: {primary_hover}; }}
        QPushButton#retryButton:pressed {{ background: {primary_pressed}; }}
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
