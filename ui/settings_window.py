import sys

from PySide6.QtWidgets import (QDialog, QStyle, QStyledItemDelegate, QVBoxLayout, QHBoxLayout, QLabel,
                               QLineEdit, QTextEdit, QPushButton, QComboBox,
                               QListWidget, QListWidgetItem, QStackedWidget, QWidget, QFrame, QScrollArea,
                               QSpinBox, QCheckBox, QSlider, QToolButton, QButtonGroup, QSizePolicy)
from PySide6.QtCore import QEvent, QRectF, Qt, QSize, Signal, QVariantAnimation, QEasingCurve, QTimer
from PySide6.QtGui import QColor, QIcon, QKeySequence, QPainter, QPainterPath, QPixmap, QPen
from ui.ui_main_window import _tool_icon
from ui.corners import continuous_path, surface, WINDOW, PANEL, CONTROL
from core.config import (
    DEFAULT_CONFIG, TRANSLATION_LANGUAGES, load_app_config, save_app_config, ICON_PATH,
    PIPER_DIR, PIPER_EXE, PIPER_MODEL,
)
from core.pet_pack import discover_pet_packs
from core.tts_engine import list_audio_output_devices
from ui.theme import (
    THEME_LABELS,
    THEME_ORDER,
    normalize_theme,
    theme_palette,
    effective_theme,
)


THEME_TOOLTIPS = {
    "fluent": "蓝紫渐变、分层卡片和清晰的操作区",
    "apple": "明亮留白、大号译文和细分隔线",
    "raycast": "紧凑的深色布局，适合夜间使用",
    "peach": "奶杏底色、莓粉按钮和圆润的卡片",
}


class SidebarDelegate(QStyledItemDelegate):
    def paint(self, painter, option, index):
        colors = self.parent().window().colors
        selected = option.state & QStyle.State_Selected
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        rect = option.rect.adjusted(0, 3, 0, -3)
        if selected or option.state & QStyle.State_MouseOver:
            color = colors["primary"] if selected else colors["active"]
            painter.fillPath(continuous_path(rect, CONTROL), QColor(color))
        font = option.font
        font.setPixelSize(13)
        font.setBold(bool(selected))
        painter.setFont(font)
        painter.setPen(QColor("white" if selected else colors["sidebar_text"]))
        painter.drawText(rect.adjusted(12, 0, -8, 0), Qt.AlignVCenter | Qt.AlignLeft, index.data())
        painter.restore()


class ThemeCheckBox(QCheckBox):
    def __init__(self, title):
        super().__init__(title)
        self.setAttribute(Qt.WA_Hover)
        self.setCursor(Qt.PointingHandCursor)

    def paintEvent(self, event):
        colors = self.window().colors
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.translate(3, (self.height() - 18) // 2)
        box = QRectF(0, 0, 18, 18)
        hover = self.isEnabled() and self.underMouse()
        accent = colors["primary_pressed" if self.isDown() else "primary_hover" if hover else "primary"]
        if not self.isEnabled():
            painter.setOpacity(.5)
        if self.hasFocus():
            painter.strokePath(continuous_path(box.adjusted(-2, -2, 2, 2), 8),
                               QPen(QColor(colors["ai_accent"]), 1.5))
        if self.isChecked():
            painter.fillPath(continuous_path(box, 6), QColor(accent))
            tick = QPainterPath()
            tick.moveTo(4.5, 9.2)
            tick.lineTo(7.6, 12.2)
            tick.lineTo(13.6, 5.8)
            painter.strokePath(tick, QPen(Qt.white, 2.1, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        else:
            path = continuous_path(box.adjusted(.75, .75, -.75, -.75), 5.5)
            painter.fillPath(path, QColor(colors["settings_hover" if hover else "settings_input"]))
            stroke = QColor(accent if hover else colors["muted"])
            if not hover:
                stroke.setAlphaF(.65)
            painter.strokePath(path, QPen(stroke, 1.5))
        painter.resetTransform()
        painter.setPen(QColor(colors["text"]))
        painter.drawText(self.rect().adjusted(31, 0, 0, 0), Qt.AlignLeft | Qt.AlignVCenter, self.text())
        painter.end()


class ModeSwitch(QCheckBox):
    def __init__(self):
        super().__init__("极简模式")
        self.setStyleSheet("min-height: 46px; max-height: 46px;")
        self.setCursor(Qt.PointingHandCursor)
        self.slide = QVariantAnimation(self, duration=150)
        self.slide.setEasingCurve(QEasingCurve.OutCubic)
        self.slide.valueChanged.connect(lambda _: self.update())
        self.toggled.connect(self._animate)

    def hitButton(self, pos):
        return self.rect().contains(pos)

    def _animate(self, checked):
        start = self.slide.currentValue() if self.slide.state() == QVariantAnimation.Running else float(not checked)
        self.slide.stop()
        if self.isVisible():
            self.slide.setStartValue(start)
            self.slide.setEndValue(float(checked))
            self.slide.start()

    def paintEvent(self, event):
        colors = self.window().colors
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        box = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        p.setPen(QPen(QColor(colors["primary" if self.hasFocus() else "border"]), 1.5 if self.hasFocus() else 1))
        p.setBrush(QColor(colors["settings_hover" if self.underMouse() else "settings_card"]))
        p.drawPath(continuous_path(box, PANEL))
        p.setPen(QColor(colors["text"]))
        font = p.font()
        font.setBold(True)
        p.setFont(font)
        p.drawText(self.rect().adjusted(18, 0, -70, 0), Qt.AlignLeft | Qt.AlignVCenter, self.text())
        track = QRectF(self.width() - 60, (self.height() - 24) / 2, 42, 24)
        p.setPen(Qt.NoPen)
        color = QColor(colors["primary" if self.isChecked() else "muted"])
        if not self.isChecked():
            color.setAlphaF(.48)
        p.setBrush(color)
        p.drawRoundedRect(track, 12, 12)
        progress = self.slide.currentValue() if self.slide.state() == QVariantAnimation.Running else float(self.isChecked())
        p.setBrush(Qt.white)
        p.drawEllipse(QRectF(track.x() + 2 + 18 * progress, track.y() + 2, 20, 20))
        p.end()


class ClearArrowComboBox(QComboBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._arrow_color = QColor("#6B7280")

    def set_arrow_color(self, color):
        self._arrow_color = QColor(color)
        self.update()

    def showPopup(self):
        popup = self.view().window()
        if popup is not self.window():
            popup.setAttribute(Qt.WA_TranslucentBackground)
            popup.setWindowFlag(Qt.FramelessWindowHint)
            colors = self.window().colors
            surface(popup, colors["surface"], CONTROL, colors["border"])
        super().showPopup()

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(self._arrow_color)
        font = painter.font()
        font.setFamily("Segoe UI Symbol")
        font.setPixelSize(15)
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(
            self.width() - 39,
            0,
            38,
            self.height(),
            Qt.AlignCenter,
            "▾",
        )


class AudioOutputComboBox(ClearArrowComboBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.addItem("跟随系统默认设备", "")
        self._devices = ()

    def refresh_devices(self, selected=None):
        if selected is None:
            selected = self.currentData()
        devices = list_audio_output_devices()
        if devices is not None:
            self._devices = tuple(dict.fromkeys(devices))
        self.clear()
        self.addItem("跟随系统默认设备", "")
        for device in self._devices:
            self.addItem(device, device)
        if selected and self.findData(selected) < 0:
            self.addItem(f"{selected}（当前不可用）", selected)
        self.setCurrentIndex(max(0, self.findData(selected)))

    def showPopup(self):
        self.refresh_devices()
        super().showPopup()


def create_theme_preview(theme_name):
    palette = theme_palette(theme_name)
    preview = QPixmap(200, 100)
    preview.fill(Qt.transparent)
    painter = QPainter(preview)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(QColor(palette["border"]))
    painter.setBrush(QColor(palette["window_bg"]))
    painter.drawPath(continuous_path(QRectF(1, 1, 198, 98), WINDOW))
    painter.setPen(Qt.NoPen)
    for key, x, y, w, h in [
        ("surface_subtle" if theme_name == "apple" else "surface", 13, 12, 174, 29),
        ("muted", 23, 23, 97, 5), ("primary", 145, 47, 41, 15),
        ("ai_accent", 14, 53, 49, 5), ("text", 14, 72, 144, 6),
    ]:
        painter.setBrush(QColor(palette[key]))
        r = min(h / 2, palette["control"])
        painter.drawPath(continuous_path(QRectF(x, y, w, h), r))
    painter.end()
    preview.setDevicePixelRatio(2)
    return preview


class RoundedDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent, Qt.Dialog | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.colors = theme_palette("fluent")
        self.sidebar_width = 0

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        w, h = self.width() - 1, self.height() - 1
        path = continuous_path(QRectF(0, 0, w, h), WINDOW if self.sidebar_width else 24)
        painter.translate(.5, .5)
        painter.fillPath(path, QColor(self.colors["settings_bg"]))
        if self.sidebar_width:
            painter.save()
            painter.setClipRect(0, 0, self.sidebar_width, h)
            painter.fillPath(path, QColor(self.colors["settings_sidebar"]))
            painter.restore()
        painter.setPen(QPen(QColor(self.colors["border"]), 1))
        painter.drawPath(path)
        painter.end()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and event.position().y() < 64:
            if self.windowHandle().startSystemMove():
                return
        super().mousePressEvent(event)


class SettingsNotice(RoundedDialog):
    def __init__(self, parent, title, message, warning=False):
        super().__init__(parent)
        self.setWindowModality(Qt.WindowModal)
        self.colors = parent.colors
        self.setWindowTitle(title)
        self.setFixedWidth(400 if len(message) > 45 else 320)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(12)
        heading = QLabel(title)
        heading.setObjectName("noticeHeading")
        body = QLabel(message)
        body.setTextFormat(Qt.PlainText)
        body.setWordWrap(True)
        body.setTextInteractionFlags(Qt.TextSelectableByMouse)
        confirm = QPushButton("知道了" if warning else "好")
        confirm.setDefault(True)
        confirm.setCursor(Qt.PointingHandCursor)
        confirm.clicked.connect(self.accept)
        layout.addWidget(heading)
        layout.addWidget(body)
        layout.addSpacing(4)
        layout.addWidget(confirm)
        colors = self.colors
        self.setStyleSheet(f"""
            QLabel {{ color: {colors['text']}; background: transparent; font-size: 14px; }}
            QLabel#noticeHeading {{ font-size: 18px; font-weight: 700; }}
            QPushButton {{ background: transparent; color: white; border: none;
                padding: 9px; font-size: 14px; font-weight: 600; }}
        """)
        surface(confirm, colors["primary"], hover=colors["primary_hover"], pressed=colors["primary_pressed"])
        self.adjustSize()

    def showEvent(self, event):
        parent = self.parentWidget()
        parent.shade.setGeometry(parent.rect())
        parent.shade.show()
        parent.shade.raise_()
        super().showEvent(event)

    def hideEvent(self, event):
        self.parentWidget().shade.hide()
        super().hideEvent(event)

    @classmethod
    def information(cls, parent, title, message):
        notice = cls(parent, title, message)
        notice.exec()
        notice.deleteLater()

    @classmethod
    def warning(cls, parent, title, message):
        notice = cls(parent, title, message, warning=True)
        notice.exec()
        notice.deleteLater()


class ShortcutRecorder(QPushButton):
    """Record a single chord and keep the previous value until it is valid."""
    def __init__(self, default):
        super().__init__(default)
        self.value = default
        self.recording = False
        self.setAutoDefault(False)
        self.setMinimumWidth(180)
        self.setCursor(Qt.PointingHandCursor)
        self.clicked.connect(self.begin)

    def begin(self):
        self.setFocus()
        self.recording = True
        self.setText("请按组合键…")

    def finish(self, value):
        self.value = value
        self.recording = False
        self.setText(value)

    def focusOutEvent(self, event):
        self.finish(self.value)
        super().focusOutEvent(event)

    def keyPressEvent(self, event):
        if not self.recording:
            return super().keyPressEvent(event)
        key = event.key()
        if key == Qt.Key_Escape:
            self.finish(self.value)
        elif key not in (Qt.Key_Control, Qt.Key_Shift, Qt.Key_Alt, Qt.Key_Meta):
            value = QKeySequence(event.keyCombination()).toString(QKeySequence.PortableText)
            if valid_shortcut(value):
                self.finish(value)
            else:
                self.setText("组合无效，请重按")
        event.accept()


def valid_shortcut(value):
    import re
    if re.fullmatch(r"Shift\+[A-Z0-9]", value):
        return False
    if value in ("Ctrl+C", "Ctrl+V", "Ctrl+X", "Ctrl+A", "Ctrl+Z", "Alt+F4", "Alt+Tab", "Ctrl+S"):
        return False
    return bool(re.fullmatch(r"(?:(?:Ctrl|Alt|Shift)\+)+(?:[A-Z0-9]|F[1-9]|F1[0-2])|F[1-9]|F1[0-2]", value))


class SettingsWindow(RoundedDialog):
    def __init__(self, *, registered_keys=None):
        # An owned dialog disappears from the Windows taskbar with its tray-only owner.
        super().__init__()
        self.setWindowFlags(Qt.Window | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                            | Qt.WindowMinimizeButtonHint | Qt.WindowCloseButtonHint)
        self.setAttribute(Qt.WA_QuitOnClose, False)
        self.registered_keys = registered_keys
        self.setWindowTitle("设置 · ManboShot")
        self.setFixedSize(820, 620)
        
        icon_file = ICON_PATH / "icon.ico"
        if icon_file.exists():
            self.setWindowIcon(QIcon(str(icon_file)))
            
        self.init_ui()
        self._load_current()

    def init_ui(self):
        main_layout = QHBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # ================= Sidebar =================
        self.sidebar_panel = QFrame()
        self.sidebar_panel.setObjectName("sidebarPanel")
        self.sidebar_panel.setFixedWidth(190)
        self.sidebar_width = self.sidebar_panel.width()
        sidebar_layout = QVBoxLayout(self.sidebar_panel)
        sidebar_layout.setContentsMargins(14, 24, 14, 18)
        sidebar_layout.setSpacing(2)

        self.sidebar_brand = QLabel("ManboShot")
        self.sidebar_brand.setObjectName("sidebarBrand")
        self.sidebar_caption = QLabel("偏好设置")
        self.sidebar_caption.setObjectName("sidebarCaption")

        self.sidebar = QListWidget()
        self.sidebar.setObjectName("sidebar")
        self.sidebar.setMouseTracking(True)
        self.sidebar.setItemDelegate(SidebarDelegate(self.sidebar))
        self.sidebar.setFocusPolicy(Qt.NoFocus)
        self.sidebar.currentRowChanged.connect(self.change_page)

        self.options = {}
        self.numbers = {}
        self.page_translation = self.create_translation_page()
        self.page_shortcuts = self.create_shortcuts_page()
        self.page_general = self.create_desktop_page()
        pages = [
            ("翻译与识别", "设置目标语言、截图识别和 AI 翻译服务", self.page_translation),
            ("外观与布局", "选择主题和显示模式，调整翻译窗口", self.create_appearance_page()),
            ("快捷键与划词", "点击快捷键后按下新组合，按 Esc 取消录制", self.page_shortcuts),
            ("语音朗读", "选择朗读引擎、声音风格和输出设备", self.create_tts_page()),
            ("桌面与系统", "管理桌面宠物、开机启动和版本更新", self.page_general),
        ]
        self.stacked_widget = QStackedWidget()
        for title, description, page in pages:
            self.stacked_widget.addWidget(page)
            item = QListWidgetItem(title)
            item.setData(Qt.UserRole, description)
            item.setSizeHint(QSize(150, 44))
            self.sidebar.addItem(item)

        sidebar_layout.addWidget(self.sidebar_brand)
        sidebar_layout.addWidget(self.sidebar_caption)
        sidebar_layout.addSpacing(22)
        sidebar_layout.addWidget(self.sidebar)

        # ================= Right Content Area =================
        self.right_widget = QWidget()
        self.right_widget.setObjectName("rightWidget")
        right_layout = QVBoxLayout(self.right_widget)
        right_layout.setContentsMargins(28, 24, 28, 20)
        right_layout.setSpacing(16)

        self.page_title = QLabel()
        self.page_title.setObjectName("pageTitle")
        self.page_description = QLabel()
        self.page_description.setObjectName("pageDescription")

        # ================= Bottom Buttons =================
        btn_layout = QHBoxLayout()
        btn_layout.addStretch()
        
        self.cancel_btn = QPushButton("取消")
        self.cancel_btn.setObjectName("cancelBtn")
        self.cancel_btn.setCursor(Qt.PointingHandCursor)
        self.cancel_btn.clicked.connect(self.reject)
        
        self.save_btn = QPushButton("保存配置")
        self.save_btn.setObjectName("saveBtn")
        self.save_btn.setCursor(Qt.PointingHandCursor)
        self.save_btn.clicked.connect(self.save_settings)
        
        btn_layout.addWidget(self.cancel_btn)
        btn_layout.addWidget(self.save_btn)

        header = QHBoxLayout()
        header.addWidget(self.page_title, 1)
        self.minimize_button = QToolButton()
        self.close_button = QToolButton()
        for button, label, action in (
            (self.minimize_button, "最小化", self.showMinimized),
            (self.close_button, "关闭", self.reject),
        ):
            button.setObjectName("windowControl")
            button.setToolTip(label)
            button.setFixedSize(30, 30)
            button.setCursor(Qt.PointingHandCursor)
            button.clicked.connect(action)
            header.addWidget(button)
        right_layout.addLayout(header)
        right_layout.addWidget(self.page_description)
        right_layout.addWidget(self.stacked_widget)
        right_layout.addLayout(btn_layout)

        main_layout.addWidget(self.sidebar_panel)
        main_layout.addWidget(self.right_widget)

        self.shade = QFrame(self)
        surface(self.shade, QColor(8, 12, 20, 65), WINDOW)
        self.shade.hide()
        self.sidebar.setCurrentRow(0)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "shade"):
            self.shade.setGeometry(self.rect())

    def change_page(self, index):
        self.stacked_widget.setCurrentIndex(index)
        item = self.sidebar.item(index)
        if item:
            self.page_title.setText(item.text())
            self.page_description.setText(item.data(Qt.UserRole))

    def create_card(self, title, description, inner_layout):
        card = QFrame()
        card.setProperty("class", "settings-card")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(18, 16, 18, 16)
        card_layout.setSpacing(10)

        header_layout = QVBoxLayout()
        header_layout.setSpacing(4)
        title_lbl = QLabel(title)
        title_lbl.setProperty("class", "card-title")
        header_layout.addWidget(title_lbl)
        
        if description:
            desc_lbl = QLabel(description)
            desc_lbl.setProperty("class", "card-desc")
            desc_lbl.setWordWrap(True)
            header_layout.addWidget(desc_lbl)
        
        card_layout.addLayout(header_layout)
        
        divider = QFrame()
        divider.setFrameShape(QFrame.HLine)
        divider.setProperty("class", "card-divider")
        card_layout.addWidget(divider)
        
        card_layout.addLayout(inner_layout)
        return card

    connection_result = Signal(str)

    def check_connection(self):
        import threading
        from core.translator import create_ai_client, friendly_ai_error
        model = self.ep_input.text().strip()
        client = create_ai_client({"DOUBAO_API_KEY": self.key_input.text(),
                                   "AI_BASE_URL": self.base_url_input.text()})
        if not client or not model:
            self.connection_button.setText("请填写密钥和模型后重试")
            return
        self.connection_button.setEnabled(False)
        self.connection_button.setText("正在测试…")

        def test():
            try:
                result = client.chat.completions.create(
                    model=model, timeout=10, stream=False,
                    messages=[{"role": "user", "content": "Reply OK"}])
                message = "连接成功" if result.choices else "服务返回空结果"
            except Exception as error:
                message = friendly_ai_error(error)
            self.connection_result.emit(message)
        threading.Thread(target=test, daemon=True).start()

    def show_connection(self, message):
        self.connection_button.setEnabled(True)
        self.connection_button.setText("重新测试 · " + message)

    def _page(self):
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        area.setStyleSheet("QScrollArea { background: transparent; }")
        content = QWidget()
        area.setWidget(content)
        content.setAutoFillBackground(False)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 8, 0)
        layout.setSpacing(14)
        layout.setAlignment(Qt.AlignTop)
        return area, layout

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Wheel and isinstance(obj, (QComboBox, QSpinBox, QSlider)):
            # Let the page scroll without changing the value under the cursor.
            event.ignore()
            return True
        return super().eventFilter(obj, event)

    def _row(self, title, field):
        row = QHBoxLayout()
        label = QLabel(title)
        label.setProperty("class", "input-label")
        label.setBuddy(field)
        field.setAccessibleName(title)
        label.setFixedWidth(128)
        row.addWidget(label)
        if isinstance(field, (QSpinBox, QComboBox)):
            field.installEventFilter(self)
        row.addWidget(field, 1)
        return row

    def create_translation_page(self):
        page, outer = self._page()
        layout = QVBoxLayout()
        layout.setSpacing(10)
        self.translation_target = ClearArrowComboBox()
        for code, name in TRANSLATION_LANGUAGES.items():
            self.translation_target.addItem(name, code)
        self.translation_target.setMaxVisibleItems(10)
        layout.addLayout(self._row("目标语言", self.translation_target))
        self.screenshot_engine = ClearArrowComboBox()
        self.screenshot_engine.addItem("Google 翻译", "google")
        self.screenshot_engine.addItem("AI 翻译", "ai")
        self.screenshot_engine.addItem("仅识别文字（离线）", "ocr")
        layout.addLayout(self._row("截图翻译引擎", self.screenshot_engine))
        outer.addWidget(self.create_card("翻译", "目标语言适用于文本、划词、截图和实时字幕。", layout))
        layout = QVBoxLayout()
        layout.setSpacing(10)
        self._add_option(layout, "MERGE_PARAGRAPHS", "合并同一段落的相邻文字行")
        self._add_option(layout, "REPAIR_BACKGROUND", "修复复杂图片背景（实验性）")
        self._add_number(layout, "LIVE_INTERVAL", "实时识别间隔", 600, 10000, 100, " ms")
        outer.addWidget(self.create_card("文字识别", "", layout))
        outer.addWidget(self.create_ai_card())
        return page

    def _add_option(self, layout, key, title):
        self.options[key] = ThemeCheckBox(title)
        layout.addWidget(self.options[key])

    def _add_number(self, layout, key, name, low, high, step, unit):
        spin = self.numbers[key] = QSpinBox()
        spin.setRange(low, high)
        if key in ("WINDOW_WIDTH", "FONT_SIZE"):
            spin.setMinimum(low-step)
            spin.setSpecialValueText("跟随主题")
        spin.setSingleStep(step)
        spin.setSuffix(unit)
        layout.addLayout(self._row(name, spin))

    def create_ai_card(self):
        v_layout = QVBoxLayout()
        v_layout.setSpacing(10)
        self.key_input = QLineEdit()
        self.key_input.setEchoMode(QLineEdit.Password)
        self.key_input.setPlaceholderText("填写服务商提供的 API Key")
        self.ep_input = QLineEdit()
        self.ep_input.setPlaceholderText("模型名称或接入点 ID")
        self.base_url_input = QLineEdit()
        self.base_url_input.setPlaceholderText("https://example.com/v1")
        v_layout.addLayout(self._row("服务地址", self.base_url_input))
        v_layout.addLayout(self._row("API Key", self.key_input))
        v_layout.addLayout(self._row("模型或接入点", self.ep_input))
        self.connection_button = QPushButton("测试连接（发送一次简短请求）")
        self.connection_button.clicked.connect(self.check_connection)
        self.connection_result.connect(self.show_connection)
        v_layout.addWidget(self.connection_button)

        return self.create_card("AI 翻译服务", "兼容 OpenAI 格式。截图翻译仅发送识别出的文字。", v_layout)

    def create_tts_page(self):
        page, layout = self._page()
        engine_layout = QVBoxLayout()
        engine_layout.setSpacing(10)
        
        self.tts_combo = None
        if PIPER_EXE.is_file() and (PIPER_MODEL.is_file() or (PIPER_DIR / "en_US-lessac-medium.onnx").is_file()):
            self.tts_combo = ClearArrowComboBox()
            self.tts_combo.addItems(["纯云端语音", "混合语音（短文本使用本地语音）"])
            tts_mode = QWidget()
            mode_layout = self._row("工作模式", self.tts_combo)
            mode_layout.setContentsMargins(0, 0, 0, 0)
            tts_mode.setLayout(mode_layout)
            engine_layout.addWidget(tts_mode)

        self.ai_tts_provider_combo = ClearArrowComboBox()
        self.ai_tts_provider_combo.addItem("Edge TTS", "edge")
        if sys.platform == "win32":
            self.ai_tts_provider_combo.addItem("Windows 自带语音（离线）", "windows")
        self.ai_tts_provider_combo.addItem("自定义语音服务", "custom")
        
        self.audio_output_combo = AudioOutputComboBox()
        engine_layout.addLayout(self._row("朗读引擎", self.ai_tts_provider_combo))
        engine_layout.addLayout(self._row("输出设备", self.audio_output_combo))
        layout.addWidget(self.create_card("朗读与播放", "", engine_layout))

        custom_layout = QVBoxLayout()
        custom_layout.setSpacing(10)
        self.tts_api_format_combo = ClearArrowComboBox()
        self.tts_api_format_combo.addItem("OpenAI 兼容 · /audio/speech", "speech")
        self.tts_api_format_combo.addItem("对话语音兼容 · /chat/completions", "chat")
        self.tts_base_input = QLineEdit()
        self.tts_key_input = QLineEdit()
        self.tts_key_input.setEchoMode(QLineEdit.Password)
        self.tts_model_input = QLineEdit()
        self.tts_voice_input = QLineEdit()
        self.tts_style_input = QTextEdit()
        self.tts_style_input.setFixedHeight(72)
        self.tts_style_input.setAcceptRichText(False)
        for title, field in (
            ("接口格式", self.tts_api_format_combo),
            ("服务地址", self.tts_base_input),
            ("API Key", self.tts_key_input),
            ("模型 ID", self.tts_model_input),
            ("音色 ID", self.tts_voice_input),
            ("风格指令", self.tts_style_input),
        ):
            custom_layout.addLayout(self._row(title, field))
        self.tts_key_input.setPlaceholderText("按服务要求填写")
        self.tts_style_input.setPlaceholderText("可选，需模型支持")
        self.tts_base_input.setPlaceholderText("https://example.com/v1")
        custom_card = self.create_card("自定义语音服务", "", custom_layout)
        def update_provider():
            provider = self.ai_tts_provider_combo.currentData()
            custom_card.setVisible(provider == "custom")
            if self.tts_combo is not None:
                tts_mode.setVisible(provider != "windows")

        self.ai_tts_provider_combo.currentIndexChanged.connect(update_provider)
        update_provider()
        layout.addWidget(custom_card)
        return page

    def add_display_options(self, layout):
        options = QVBoxLayout()
        options.setSpacing(12)
        self.display_choices = {}

        def choice(key, label, items):
            combo = ClearArrowComboBox()
            for name, value in items:
                combo.addItem(name, value)
            options.addLayout(self._row(label, combo))
            self.display_choices[key] = combo

        choice("MINIMAL_ENGINE", "优先显示", [("AI 翻译", "doubao"), ("Google 翻译", "google")])
        choice("MINIMAL_TIMEOUT", "自动隐藏", [("不自动隐藏", 0)] +
               [(f"{n} 秒后", n) for n in (5, 10, 20, 30, 60)])
        for key, text in (("MINIMAL_SOURCE", "默认展开原文"), ("MINIMAL_HOVER", "悬停时显示工具栏"),
                          ("MINIMAL_DISMISS", "点击窗口外部隐藏"), ("MINIMAL_COPY", "双击译文复制")):
            self._add_option(options, key, text)
        card = self.create_card("极简模式偏好", "划词后显示译文。按 Tab 显示工具，按 Esc 隐藏。固定后暂停自动隐藏。", options)
        self.minimal_switch.toggled.connect(card.setVisible)
        card.hide()
        layout.addWidget(card)

    def create_appearance_page(self):
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(10)
        scroll, layout = self._page()
        outer.addWidget(scroll, 1)
        self.theme_group = QButtonGroup(self)
        choices = QHBoxLayout()
        choices.setSpacing(8)
        for index, name in enumerate(THEME_ORDER):
            button = QToolButton()
            button.setObjectName("themeChoice")
            button.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
            button.setIcon(QIcon(create_theme_preview(name)))
            button.setIconSize(QSize(100, 50))
            button.setText(THEME_LABELS[name])
            button.setToolTip(THEME_TOOLTIPS[name])
            button.setCheckable(True)
            button.setCursor(Qt.PointingHandCursor)
            button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            button.setFixedHeight(94)
            self.theme_group.addButton(button, index)
            choices.addWidget(button)
        self.theme_group.idClicked.connect(self.preview_theme)
        layout.addLayout(choices)
        self._add_option(layout, "FOLLOW_SYSTEM", "跟随系统深色模式")
        window = QVBoxLayout()
        window.setSpacing(10)
        layout.addWidget(self.create_card("翻译窗口", "", window))
        self._add_number(window, "WINDOW_WIDTH", "窗口宽度", 440, 960, 20, " px")
        self._add_number(window, "WINDOW_OPACITY", "不透明度", 55, 100, 5, " %")
        self._add_number(window, "FONT_SIZE", "原文与译文字号", 12, 26, 1, " px")
        self.minimal_switch = ModeSwitch()
        outer.addWidget(self.minimal_switch)
        self.add_display_options(layout)

        def reveal_preferences(enabled):
            if enabled and page.isVisible():
                QTimer.singleShot(0, scroll, lambda: scroll.ensureWidgetVisible(self.options["MINIMAL_COPY"], 0, 12))

        self.minimal_switch.toggled.connect(reveal_preferences)
        return page

    def create_desktop_page(self):
        from utils.startup import startup_enabled
        page, layout = self._page()
        layout.addWidget(self.create_pet_card())
        system = QVBoxLayout()
        system.setSpacing(12)
        self.startup = ThemeCheckBox("登录 Windows 后自动启动")
        enabled = startup_enabled()
        self.startup.setEnabled(enabled is not None)
        self.startup.setChecked(bool(enabled))
        self.was_started = bool(enabled)
        system.addWidget(self.startup)
        self._add_option(system, "CHECK_UPDATES", "自动检查 GitHub 正式版更新（启动后及每 6 小时）")
        self._add_option(system, "UPDATE_PUSH", "实时更新提醒（连接 ntfy.sh，仅接收版本通知）")
        self.options["CHECK_UPDATES"].toggled.connect(self.options["UPDATE_PUSH"].setEnabled)
        self.options["UPDATE_PUSH"].setEnabled(False)
        layout.addWidget(self.create_card("启动与更新", "", system))
        layout.addStretch()
        return page

    def create_shortcuts_page(self):
        from utils.desktop import WINDOWS
        page, layout = self._page()
        self.hotkey_show_edit = ShortcutRecorder(DEFAULT_CONFIG["HOTKEY_SHOW"])
        self.hotkey_snip_edit = ShortcutRecorder(DEFAULT_CONFIG["HOTKEY_SNIP"])
        self.selection_edit = ShortcutRecorder(DEFAULT_CONFIG["HOTKEY_SELECTION"])

        common = QVBoxLayout()
        common.setSpacing(10)
        common.addLayout(self._row("唤醒主窗口", self.hotkey_show_edit))
        common.addLayout(self._row("截图翻译", self.hotkey_snip_edit))
        description = "使用 Ctrl、Alt、Shift 配合字母、数字或 F1 至 F12，也可以单独使用功能键。"
        if not WINDOWS:
            description = "快捷键仅在应用内生效。"
        layout.addWidget(self.create_card("常用操作", description, common))
        self.selection_mode = ClearArrowComboBox()
        self.selection_mode.addItem("双按 Ctrl+C（默认）", "double_copy")
        self.selection_mode.addItem("自定义组合键", "shortcut")
        self.selection_mode.addItem("关闭划词翻译", "off")
        self.selection_mode.setMinimumWidth(210)
        self.selection_tip = QLabel()
        self.selection_tip.setProperty("class", "card-desc")
        self.selection_tip.setWordWrap(True)
        selection = QVBoxLayout()
        selection.setSpacing(10)
        selection.addLayout(self._row("触发方式", self.selection_mode))
        self.selection_row = QWidget()
        chord = self._row("划词快捷键", self.selection_edit)
        chord.setContentsMargins(0, 0, 0, 0)
        self.selection_row.setLayout(chord)
        selection.addWidget(self.selection_row)
        selection.addWidget(self.selection_tip)
        self.selection_mode.currentIndexChanged.connect(self._selection_mode_changed)
        selection_card = self.create_card("划词翻译", "", selection)
        layout.addWidget(selection_card)
        selection_card.setVisible(WINDOWS)
        reset = QPushButton("恢复默认快捷键")
        reset.clicked.connect(lambda: self._load_shortcuts(DEFAULT_CONFIG))
        layout.addWidget(reset, 0, Qt.AlignLeft)
        layout.addStretch()
        return page

    def _selection_mode_changed(self):
        mode = self.selection_mode.currentData()
        self.selection_row.setVisible(mode == "shortcut")
        self.selection_tip.setText({
            "double_copy": "选中文字后按住 Ctrl，在 0.6 秒内连按两次 C。单次复制照常使用。",
            "shortcut": "选中文字后按一次组合键，松开后自动复制并翻译。选中文字会写入剪贴板。",
            "off": "关闭后，复制文字不会触发翻译。",
        }[mode])

    def _load_shortcuts(self, config):
        for edit, key in ((self.hotkey_show_edit, "HOTKEY_SHOW"),
                          (self.hotkey_snip_edit, "HOTKEY_SNIP"),
                          (self.selection_edit, "HOTKEY_SELECTION")):
            edit.finish(config.get(key, DEFAULT_CONFIG[key]))
        self.selection_mode.setCurrentIndex(self.selection_mode.findData(config.get("SELECTION_MODE", "double_copy")))
        self._selection_mode_changed()

    def create_pet_card(self):
        pet_layout = QVBoxLayout()
        pet_layout.setSpacing(12)

        self.pet_enabled_check = ThemeCheckBox("在桌面显示宠物")
        self.pet_enabled_check.setToolTip("关闭后可从托盘菜单重新开启")
        pet_layout.addWidget(self.pet_enabled_check)

        self.pet_combo = ClearArrowComboBox()
        self.pet_combo.setMinimumHeight(42)
        for pack in discover_pet_packs():
            self.pet_combo.addItem(pack.name, pack.pet_id)
        pet_layout.addLayout(self._row("宠物角色", self.pet_combo))

        self.pet_bubble_check = ThemeCheckBox("翻译时显示结果气泡")
        self.pet_bubble_check.setToolTip("主翻译窗口仍保留完整的双引擎结果")
        pet_layout.addWidget(self.pet_bubble_check)

        scale = QWidget()
        scale_header = QHBoxLayout(scale)
        scale_header.setContentsMargins(0, 0, 0, 0)
        self.pet_scale_value = QLabel("100%")
        self.pet_scale_value.setProperty("class", "card-desc")
        self.pet_scale_slider = QSlider(Qt.Horizontal)
        self.pet_scale_slider.installEventFilter(self)
        self.pet_scale_slider.setRange(70, 140)
        self.pet_scale_slider.setSingleStep(5)
        self.pet_scale_slider.setPageStep(10)
        self.pet_scale_slider.setTickInterval(10)
        self.pet_scale_slider.valueChanged.connect(
            lambda value: self.pet_scale_value.setText(f"{value}%")
        )
        scale_header.addWidget(self.pet_scale_slider, 1)
        scale_header.addWidget(self.pet_scale_value)
        pet_layout.addLayout(self._row("宠物大小", scale))
        return self.create_card("桌面宠物", "双击打开翻译窗口，拖动调整位置，右键管理宠物。", pet_layout)

    def _load_current(self):
        config = load_app_config()
        self.colors = theme_palette(effective_theme(config))
        self.minimal_switch.setChecked(config.get("DISPLAY_MODE") == "minimal")
        self.screenshot_engine.setCurrentIndex(max(0, self.screenshot_engine.findData(config.get("SCREENSHOT_TRANSLATOR"))))
        self.translation_target.setCurrentIndex(max(0, self.translation_target.findData(config.get("TRANSLATION_TARGET"))))
        for key, combo in self.display_choices.items():
            combo.setCurrentIndex(max(0, combo.findData(config.get(key, DEFAULT_CONFIG[key]))))
        for key, box in self.options.items():
            box.setChecked(bool(config.get(key, False)))
        for key, spin in self.numbers.items():
            spin.setValue(config.get(key, DEFAULT_CONFIG[key]))
        self.key_input.setText(config.get("DOUBAO_API_KEY", ""))
        self.ep_input.setText(config.get("DOUBAO_MODEL_EP", ""))
        self.base_url_input.setText(config.get("AI_BASE_URL", "https://ark.cn-beijing.volces.com/api/v3"))
        
        if self.tts_combo is not None:
            self.tts_combo.setCurrentIndex(1 if config.get("USE_LOCAL_TTS", True) else 0)

        ai_tts_provider = config.get("AI_TTS_PROVIDER", "edge")
        self.ai_tts_provider_combo.setCurrentIndex(max(0, self.ai_tts_provider_combo.findData(ai_tts_provider)))
        self.tts_api_format_combo.setCurrentIndex(1 if config.get("TTS_API_FORMAT") == "chat" else 0)
        self.tts_key_input.setText(config.get("TTS_API_KEY", ""))
        self.tts_base_input.setText(config.get("TTS_BASE_URL", ""))
        self.tts_model_input.setText(config.get("TTS_MODEL", ""))
        self.tts_voice_input.setText(config.get("TTS_VOICE", ""))
        self.tts_style_input.setPlainText(config.get("TTS_STYLE", ""))
        
        self.audio_output_combo.refresh_devices(config.get("AUDIO_OUTPUT_DEVICE") or "")
            
        theme = normalize_theme(config.get("THEME"))
        self.theme_group.button(THEME_ORDER.index(theme)).setChecked(True)
        
        # 加载快捷键
        self._load_shortcuts(config)

        self.pet_enabled_check.setChecked(bool(config.get("PET_ENABLED", True)))
        pet_index = self.pet_combo.findData(config.get("PET_ID", "lihua"))
        self.pet_combo.setCurrentIndex(max(0, pet_index))
        self.pet_bubble_check.setChecked(bool(config.get("PET_BUBBLE_ENABLED", True)))
        self.pet_scale_slider.setValue(max(70, min(140, int(config.get("PET_SCALE", 100)))))
        
        # Apply theme immediately on load
        self.preview_theme(THEME_ORDER.index(effective_theme(config)))
        self.options["FOLLOW_SYSTEM"].toggled.connect(self._refresh_system_theme)

    def _refresh_system_theme(self):
        config = {"THEME": THEME_ORDER[self.theme_group.checkedId()],
                  "FOLLOW_SYSTEM": self.options["FOLLOW_SYSTEM"].isChecked()}
        self.preview_theme(THEME_ORDER.index(effective_theme(config)))

    def preview_theme(self, index):
        if self.isVisible():
            self.theme_group.button(index).setFocus()
        theme_name = THEME_ORDER[index]
        palette = theme_palette(theme_name)
        bg_card = palette["settings_card"]
        text_main = palette["text"]
        text_desc = palette["muted"]
        sidebar_text = palette["sidebar_text"]
        border_col = palette["border"]
        input_bg = palette["settings_input"]
        input_border = palette["settings_input_border"]
        list_hover = palette["settings_hover"]
        btn_bg = palette["settings_button"]
        btn_hover = palette["settings_button_hover"]
        btn_text = palette["settings_button_text"]
        primary_bg = palette["primary"]
        divider_col = palette["divider"]
        for combo in self.findChildren(ClearArrowComboBox):
            combo.set_arrow_color(text_desc)
        self.colors = palette
        self.update()
        _tool_icon(self.minimize_button, "\ue921", "最小化", text_desc)
        _tool_icon(self.close_button, "\ue8bb", "关闭", text_desc)
        for card in self.findChildren(QFrame):
            if card.property("class") == "settings-card":
                surface(card, bg_card, PANEL, border_col)
        for button in self.theme_group.buttons():
            surface(button, bg_card, PANEL, border_col, hover=list_hover,
                    checked=list_hover, checked_border=primary_bg)
        for button in (self.minimize_button, self.close_button):
            surface(button, None, 12, hover=list_hover, pressed=border_col)
        for button in self.findChildren(QPushButton):
            if button is self.save_btn:
                surface(button, primary_bg, hover=palette["primary_hover"], pressed=palette["primary_pressed"])
            else:
                surface(button, btn_bg, stroke=input_border, hover=btn_hover, focus=primary_bg)
        for kind in (QLineEdit, QTextEdit, QComboBox, QSpinBox):
            for field in self.findChildren(kind):
                if isinstance(field.parentWidget(), (QSpinBox, QComboBox)):
                    continue
                surface(field, input_bg, stroke=input_border, focus=primary_bg)
        self.setStyleSheet(f"""
            QDialog {{
                background-color: transparent;
                color: {text_main};
                font-family: 'Segoe UI', 'Microsoft YaHei';
            }}
            QLabel {{ color: {text_main}; }}
            QToolButton#windowControl {{
                background: transparent; color: {text_main}; border: none;
            }}
            
            QFrame#sidebarPanel {{
                background-color: transparent;
                border: none;
                border-right: 1px solid {border_col};
            }}
            QLabel#sidebarBrand {{
                color: {text_main};
                font-size: 16px;
                font-weight: 700;
            }}
            QLabel#sidebarCaption {{
                color: {sidebar_text};
                font-size: 11px;
            }}

            QListWidget#sidebar {{
                background-color: transparent;
                border: none;
                outline: none;
            }}
            QToolButton#themeChoice {{
                background: transparent; color: {text_main}; font-size: 12px;
                border: 1px solid transparent;
            }}
            QToolButton#themeChoice:checked {{ font-weight: 600; }}
            /* Right Area */
            QWidget#rightWidget {{
                background-color: transparent;
            }}
            QLabel#pageTitle {{
                color: {text_main};
                font-size: 20px;
                font-weight: 700;
            }}
            QLabel#pageDescription {{
                color: {text_desc};
                font-size: 12px;
                margin-bottom: 5px;
            }}

            /* Card styling */
            QFrame.settings-card {{
                background: transparent; border: 1px solid transparent;
            }}
            QLabel.card-title {{
                color: {text_main};
                font-size: 15px;
                font-weight: 700;
            }}
            QLabel.card-desc {{
                color: {text_desc};
                font-size: 12px;
            }}
            QFrame.card-divider {{
                background-color: {divider_col};
                min-height: 1px;
                max-height: 1px;
                border: none;
                margin: 0;
            }}

            /* Input styling */
            QLabel.input-label {{
                color: {text_main};
                font-size: 13px;
                font-weight: 500;
            }}
            QSpinBox, QLineEdit, QTextEdit, QComboBox {{
                background: transparent; color: {text_main}; border: 1px solid transparent;
                padding: 8px 12px; font-size: 13px; selection-background-color: {primary_bg};
            }}
            QSpinBox {{ padding: 5px 8px; }}
            QComboBox::drop-down {{
                background: transparent; border: none; border-left: 1px solid {input_border};
                width: 38px;
            }}
            QCheckBox {{
                color: {text_main};
                font-size: 13px;
                spacing: 7px;
                min-height: 28px;
            }}
            QCheckBox::indicator {{ width: 24px; height: 18px; }}
            QSlider::groove:horizontal {{
                height: 4px;
                background-color: {input_border};
                border-radius: 2px;
            }}
            QSlider::sub-page:horizontal {{
                background-color: {primary_bg};
                border-radius: 2px;
            }}
            QSlider::handle:horizontal {{
                width: 18px;
                height: 18px;
                margin: -7px 0;
                border-radius: 9px;
                background-color: {bg_card};
                border: 2px solid {primary_bg};
            }}
            QComboBox::down-arrow {{
                image: none;
                width: 0;
                height: 0;
            }}
            QComboBox QAbstractItemView {{
                background-color: transparent;
                color: {text_main};
                border: 1px solid transparent;
                outline: none;
                padding: 5px;
                selection-background-color: {primary_bg};
                selection-color: white;
            }}
            QComboBox QAbstractItemView::item {{
                min-height: 32px;
                padding: 4px 9px;
            }}
            
            QPushButton {{
                background: transparent; color: {btn_text}; border: 1px solid transparent;
                padding: 8px 20px; font-size: 13px; font-weight: 600;
            }}
            QPushButton#saveBtn {{ color: white; border: none; }}
            /* ScrollBar */
            QScrollBar:vertical {{
                border: none;
                background: transparent;
                width: 6px;
                margin: 0px;
            }}
            QScrollBar::handle:vertical {{
                background: {text_desc};
                min-height: 20px;
                border-radius: 3px;
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
                border: none;
                background: none;
            }}
        """)

    def save_settings(self):
        engine = self.screenshot_engine.currentData()
        if engine == "ai" and not (self.key_input.text().strip() and self.ep_input.text().strip()):
            self.sidebar.setCurrentRow(self.stacked_widget.indexOf(self.page_translation))
            self.page_translation.ensureWidgetVisible(self.key_input)
            SettingsNotice.warning(self, "截图翻译", "选择 AI 翻译前，请填写 API Key 和模型名称或接入点。")
            (self.key_input if not self.key_input.text().strip() else self.ep_input).setFocus()
            return
        keys = [self.hotkey_show_edit.value, self.hotkey_snip_edit.value]
        if self.selection_mode.currentData() == "shortcut":
            keys.append(self.selection_edit.value)
        error = ""
        if len(keys) != len(set(keys)):
            error = "有两个操作使用了相同的快捷键，请重新录制其中一个。"
        elif not all(valid_shortcut(key) for key in keys):
            error = "请使用有效组合键或功能键，避开 Ctrl+C 等常用编辑快捷键。"
        else:
            from utils.desktop import WINDOWS
            if WINDOWS and self.registered_keys is not None:
                from utils.windows_desktop import conflict_key
                occupied = conflict_key(self.registered_keys, keys)
                if occupied:
                    error = f"{occupied} 已被占用或系统保留，请重新录制。"
        if error:
            self.sidebar.setCurrentRow(self.stacked_widget.indexOf(self.page_shortcuts))
            SettingsNotice.warning(self, "快捷键不可用", error)
            return
        theme_val = THEME_ORDER[self.theme_group.checkedId()]
        ai_tts_provider = self.ai_tts_provider_combo.currentData()
        new_config = {
            "DISPLAY_MODE": "minimal" if self.minimal_switch.isChecked() else "standard",
            "TRANSLATION_TARGET": self.translation_target.currentData(),
            "SCREENSHOT_TRANSLATOR": engine,
            "DOUBAO_API_KEY": self.key_input.text().strip(),
            "DOUBAO_MODEL_EP": self.ep_input.text().strip(),
            "AI_BASE_URL": self.base_url_input.text().strip(),
            "THEME": theme_val,
            "AI_TTS_PROVIDER": ai_tts_provider,
            "TTS_API_FORMAT": self.tts_api_format_combo.currentData(),
            "TTS_API_KEY": self.tts_key_input.text().strip(),
            "TTS_BASE_URL": self.tts_base_input.text().strip(),
            "TTS_MODEL": self.tts_model_input.text().strip(),
            "TTS_VOICE": self.tts_voice_input.text().strip(),
            "TTS_STYLE": self.tts_style_input.toPlainText().strip(),
            "AUDIO_OUTPUT_DEVICE": self.audio_output_combo.currentData(),
            "HOTKEY_SHOW": keys[0],
            "HOTKEY_SNIP": keys[1],
            "SELECTION_MODE": self.selection_mode.currentData(),
            "HOTKEY_SELECTION": self.selection_edit.value,
            "PET_ENABLED": self.pet_enabled_check.isChecked(),
            "PET_ID": self.pet_combo.currentData() or "lihua",
            "PET_BUBBLE_ENABLED": self.pet_bubble_check.isChecked(),
            "PET_SCALE": self.pet_scale_slider.value(),
        }
        new_config.update({key: box.isChecked() for key, box in self.options.items()})
        new_config.update({key: combo.currentData() for key, combo in self.display_choices.items()})
        for key, spin in self.numbers.items():
            new_config[key] = 0 if spin.specialValueText() and spin.value() == spin.minimum() else spin.value()
        if self.tts_combo is not None:
            new_config["USE_LOCAL_TTS"] = self.tts_combo.currentIndex() == 1
        merged_config = load_app_config()
        merged_config.update(new_config)
        if not save_app_config(merged_config):
            SettingsNotice.warning(self, "保存失败", "无法写入配置文件，请检查目录权限和磁盘空间。")
            return
        if self.startup.isChecked() != self.was_started:
            from utils.startup import set_startup
            try:
                set_startup(self.startup.isChecked())
            except OSError:
                SettingsNotice.warning(self, "启动项", "无法更新 Windows 启动项，其他设置已保存。")
                self.accept()
                return
        SettingsNotice.information(self, "设置已保存", "新的偏好设置已生效。")
        self.accept()
