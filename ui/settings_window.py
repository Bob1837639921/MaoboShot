from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel, 
                               QLineEdit, QTextEdit, QPushButton, QMessageBox, QComboBox,
                               QListWidget, QListWidgetItem, QStackedWidget, QWidget, QFrame, QScrollArea,
                               QKeySequenceEdit, QSpinBox, QCheckBox, QSlider, QToolButton, QButtonGroup, QSizePolicy)
from PySide6.QtCore import QRectF, Qt, QSize, Signal
from PySide6.QtGui import QColor, QIcon, QKeySequence, QPainter, QPainterPath, QPixmap
from core.config import load_app_config, save_app_config, ICON_PATH
from core.pet_pack import discover_pet_packs
from core.tts_engine import list_audio_output_devices
from ui.theme import (
    THEME_LABELS,
    THEME_ORDER,
    normalize_theme,
    theme_palette,
)


THEME_TOOLTIPS = {
    "fluent": "蓝紫渐变、分层卡片和清晰的操作区",
    "apple": "明亮留白、大号译文和细分隔线",
    "raycast": "紧凑的深色布局，适合夜间使用",
    "peach": "奶杏底色、莓粉按钮和圆润的卡片",
}


class ClearArrowComboBox(QComboBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._arrow_color = QColor("#6B7280")

    def set_arrow_color(self, color):
        self._arrow_color = QColor(color)
        self.update()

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
    painter.drawRoundedRect(QRectF(1, 1, 198, 98), palette["radius"], palette["radius"])
    painter.setPen(Qt.NoPen)
    for key, x, y, w, h in [
        ("surface_subtle" if theme_name == "apple" else "surface", 13, 12, 174, 29),
        ("muted", 23, 23, 97, 5), ("primary", 145, 47, 41, 15),
        ("ai_accent", 14, 53, 49, 5), ("text", 14, 72, 144, 6),
    ]:
        painter.setBrush(QColor(palette[key]))
        r = min(h / 2, palette["control"])
        painter.drawRoundedRect(QRectF(x, y, w, h), r, r)
    painter.end()
    preview.setDevicePixelRatio(2)
    return preview


class SettingsWindow(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("设置 · ManboShot")
        self.setFixedSize(820, 620)
        
        icon_file = ICON_PATH / "icon.ico"
        if icon_file.exists():
            self.setWindowIcon(QIcon(str(icon_file)))
            
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setWindowFlags(self.windowFlags() | Qt.WindowStaysOnTopHint)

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
        sidebar_layout = QVBoxLayout(self.sidebar_panel)
        sidebar_layout.setContentsMargins(14, 24, 14, 18)
        sidebar_layout.setSpacing(2)

        self.sidebar_brand = QLabel("ManboShot")
        self.sidebar_brand.setObjectName("sidebarBrand")
        self.sidebar_caption = QLabel("偏好设置")
        self.sidebar_caption.setObjectName("sidebarCaption")

        self.sidebar = QListWidget()
        self.sidebar.setObjectName("sidebar")
        self.sidebar.setFocusPolicy(Qt.NoFocus)
        self.sidebar.currentRowChanged.connect(self.change_page)

        items = ["AI 翻译", "语音与 TTS", "桌面宠物", "通用设置", "截图与外观"]
        for item_text in items:
            item = QListWidgetItem(item_text)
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

        self.stacked_widget = QStackedWidget()
        
        self.page_ai = self.create_ai_page()
        self.page_tts = self.create_tts_page()
        self.page_pet = self.create_pet_page()
        self.page_general = self.create_general_page()

        self.stacked_widget.addWidget(self.page_ai)
        self.stacked_widget.addWidget(self.page_tts)
        self.stacked_widget.addWidget(self.page_pet)
        self.stacked_widget.addWidget(self.page_general)
        self.stacked_widget.addWidget(self.create_capture_page())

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

        right_layout.addWidget(self.page_title)
        right_layout.addWidget(self.page_description)
        right_layout.addWidget(self.stacked_widget)
        right_layout.addLayout(btn_layout)

        main_layout.addWidget(self.sidebar_panel)
        main_layout.addWidget(self.right_widget)

        self.sidebar.setCurrentRow(0)

    def change_page(self, index):
        self.stacked_widget.setCurrentIndex(index)
        titles = ["AI 翻译", "语音与 TTS", "桌面宠物", "通用设置", "截图与外观"]
        descriptions = [
            "连接兼容 OpenAI 格式的模型服务",
            "选择朗读引擎、服务商与声音风格",
            "管理桌面伙伴、结果气泡与角色资源",
            "点选主题即可预览，保存配置后应用到所有窗口。",
            "选择截图引擎，调整实时识别和主窗口显示效果",
        ]
        if 0 <= index < len(titles):
            self.page_title.setText(titles[index])
            self.page_description.setText(descriptions[index])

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

    def create_capture_page(self):
        from utils.startup import startup_enabled
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setSpacing(12)
        engine_row = QHBoxLayout()
        engine_label = QLabel("截图翻译引擎")
        engine_label.setProperty("class", "input-label")
        self.screenshot_engine = ClearArrowComboBox()
        self.screenshot_engine.addItem("Google 翻译", "google")
        self.screenshot_engine.addItem("AI 翻译", "ai")
        self.screenshot_engine.addItem("仅识别文字（离线）", "ocr")
        engine_label.setBuddy(self.screenshot_engine)
        engine_row.addWidget(engine_label)
        engine_row.addSpacing(12)
        engine_row.addWidget(self.screenshot_engine, 1)
        layout.addLayout(engine_row)

        self.options = {}
        for key, title in (("MERGE_PARAGRAPHS", "合并同一段落的相邻文字行"),
                           ("REPAIR_BACKGROUND", "修复复杂图片背景（实验性）"),
                           ("FOLLOW_SYSTEM", "跟随系统深色模式"),
                           ("CHECK_UPDATES", "自动检查 GitHub 正式版更新（启动后及每 6 小时）"),
                           ("UPDATE_PUSH", "实时更新提醒（连接 ntfy.sh，仅接收版本通知）")):
            self.options[key] = QCheckBox(title)
            layout.addWidget(self.options[key])
        self.options["CHECK_UPDATES"].toggled.connect(self.options["UPDATE_PUSH"].setEnabled)
        self.options["UPDATE_PUSH"].setEnabled(False)
        self.startup = QCheckBox("登录 Windows 后自动启动")
        enabled = startup_enabled()
        self.startup.setEnabled(enabled is not None)
        self.startup.setChecked(bool(enabled))
        self.was_started = bool(enabled)
        layout.addWidget(self.startup)
        self.numbers = {}
        for key, name, low, high, step, unit in (
            ("LIVE_INTERVAL", "实时识别间隔", 600, 10000, 100, " ms"),
            ("WINDOW_WIDTH", "主窗宽度", 440, 960, 20, " px"),
            ("WINDOW_OPACITY", "主窗不透明度", 55, 100, 5, " %"),
            ("FONT_SIZE", "原文与译文字号", 12, 26, 1, " px"),
        ):
            row = QHBoxLayout()
            row.addWidget(QLabel(name), 1)
            spin = self.numbers[key] = QSpinBox()
            spin.setRange(low, high)
            if key in ("WINDOW_WIDTH", "FONT_SIZE"):
                spin.setMinimum(low-step)
                spin.setSpecialValueText("跟随主题")
            spin.setSingleStep(step)
            spin.setSuffix(unit)
            spin.setFixedWidth(150)
            row.addWidget(spin)
            layout.addLayout(row)
        layout.addStretch()
        return page

    def create_ai_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(20)

        v_layout = QVBoxLayout()
        v_layout.setSpacing(10)

        self.key_input = QLineEdit()
        self.key_input.setEchoMode(QLineEdit.Password)
        self.key_input.setPlaceholderText("例如: sk-xxxxxxxx...")
        
        key_label = QLabel("API Key")
        key_label.setProperty("class", "input-label")
        v_layout.addWidget(key_label)
        v_layout.addWidget(self.key_input)

        self.ep_input = QLineEdit()
        self.ep_input.setPlaceholderText("例如: ep-2024xxxxxx-xxxxx 或 gpt-4o")
        
        ep_label = QLabel("模型名称或接入点 (Model)")
        ep_label.setProperty("class", "input-label")
        v_layout.addWidget(ep_label)
        v_layout.addWidget(self.ep_input)
        
        self.base_url_input = QLineEdit()
        self.base_url_input.setPlaceholderText("例如: https://ark.cn-beijing.volces.com/api/v3")
        
        base_url_label = QLabel("API Base URL")
        base_url_label.setProperty("class", "input-label")
        v_layout.addWidget(base_url_label)
        v_layout.addWidget(self.base_url_input)
        self.connection_button = QPushButton("测试连接（发送一次简短请求）")
        self.connection_button.clicked.connect(self.check_connection)
        self.connection_result.connect(self.show_connection)
        v_layout.addWidget(self.connection_button)

        card = self.create_card(
            "AI 大模型配置 (兼容 OpenAI 格式)", 
            "截图选择 AI 时，仅将识别出的文字发送给下方模型。普通翻译沿用原设置。",
            v_layout
        )
        layout.addWidget(card)
        layout.addStretch()
        return page

    def create_tts_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(20)

        # Engine Card
        engine_layout = QVBoxLayout()
        engine_layout.setSpacing(10)
        
        self.tts_combo = ClearArrowComboBox()
        self.tts_combo.addItems(["☁️ 纯云端语音 (发音纯正/依赖网络)", "⚡ 混合语音 (短文本极速本地响应)"])
        
        tts_label = QLabel("引擎工作模式")
        tts_label.setProperty("class", "input-label")
        engine_layout.addWidget(tts_label)
        engine_layout.addWidget(self.tts_combo)
        
        self.ai_tts_provider_combo = ClearArrowComboBox()
        self.ai_tts_provider_combo.addItems(["Edge TTS", "自定义语音服务"])
        
        provider_label = QLabel("云端 AI 提供商")
        provider_label.setProperty("class", "input-label")
        engine_layout.addWidget(provider_label)
        engine_layout.addWidget(self.ai_tts_provider_combo)

        engine_card = self.create_card("语音引擎设置", "配置文本朗读的基础行为和提供商。", engine_layout)
        layout.addWidget(engine_card)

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
            ("服务地址（Base URL）", self.tts_base_input),
            ("API Key（按服务要求填写）", self.tts_key_input),
            ("模型 ID", self.tts_model_input),
            ("音色 ID", self.tts_voice_input),
            ("风格指令（可选，需模型支持）", self.tts_style_input),
        ):
            label = QLabel(title)
            label.setProperty("class", "input-label")
            label.setBuddy(field)
            custom_layout.addWidget(label)
            custom_layout.addWidget(field)
        self.tts_base_input.setPlaceholderText("https://example.com/v1")
        custom_card = self.create_card("自定义语音服务", "", custom_layout)
        custom_card.setHidden(True)
        self.ai_tts_provider_combo.currentIndexChanged.connect(
            lambda index: custom_card.setVisible(index == 1)
        )
        
        scroll_area = QScrollArea()
        scroll_area.setWidgetResizable(True)
        scroll_area.setFrameShape(QFrame.NoFrame)
        scroll_area.setStyleSheet("QScrollArea { background-color: transparent; }")
        
        inner_widget = QWidget()
        inner_widget.setObjectName("ttsScrollContent")
        inner_widget.setStyleSheet("QWidget#ttsScrollContent { background-color: transparent; }")
        inner_layout = QVBoxLayout(inner_widget)
        inner_layout.setContentsMargins(0, 0, 0, 0)
        inner_layout.addWidget(engine_card)
        inner_layout.addWidget(custom_card)
        inner_layout.addStretch()
        
        scroll_area.setWidget(inner_widget)
        layout.addWidget(scroll_area)
        return page

    def create_general_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(20)

        # General Card
        g_layout = QVBoxLayout()
        g_layout.setSpacing(10)

        self.player_combo = ClearArrowComboBox()
        self.player_combo.addItems(["内置播放器（pygame）", "mpv（需单独安装）"])
        self.player_combo.currentIndexChanged.connect(self._on_player_changed)
        p_lbl = QLabel("朗读播放器")
        p_lbl.setProperty("class", "input-label")
        g_layout.addWidget(p_lbl)
        g_layout.addWidget(self.player_combo)

        self.audio_output_combo = AudioOutputComboBox()
        self.audio_output_combo.setToolTip("使用 pygame 时，选择 ManboShot 朗读的输出设备")
        output_label = QLabel("朗读输出设备")
        output_label.setProperty("class", "input-label")
        output_label.setBuddy(self.audio_output_combo)
        g_layout.addWidget(output_label)
        g_layout.addWidget(self.audio_output_combo)
        self.player_combo.currentIndexChanged.connect(
            lambda index: self.audio_output_combo.setEnabled(index == 0)
        )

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

        from utils.desktop import WINDOWS
        if not WINDOWS:
            g_layout.addWidget(QLabel("快捷键仅在应用内生效，系统托盘菜单也可启动截图。"))
        self.hotkey_show_edit = QKeySequenceEdit()
        self.hotkey_show_edit.setToolTip("按键盘键组合设置唤醒热键")
        show_lbl = QLabel("唤醒主界面快捷键")
        show_lbl.setProperty("class", "input-label")
        g_layout.addWidget(show_lbl)
        g_layout.addWidget(self.hotkey_show_edit)

        self.hotkey_snip_edit = QKeySequenceEdit()
        self.hotkey_snip_edit.setToolTip("按键盘键组合设置截图翻译热键")
        snip_lbl = QLabel("截图翻译快捷键")
        snip_lbl.setProperty("class", "input-label")
        g_layout.addWidget(snip_lbl)
        g_layout.addWidget(self.hotkey_snip_edit)

        card = self.create_card("朗读与快捷键", "", g_layout)
        layout.addWidget(card)
        layout.addStretch()
        return page

    def create_pet_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(20)

        pet_layout = QVBoxLayout()
        pet_layout.setSpacing(12)

        self.pet_enabled_check = QCheckBox("在桌面显示宠物")
        self.pet_enabled_check.setToolTip("关闭后可从托盘菜单重新开启")
        pet_layout.addWidget(self.pet_enabled_check)

        pet_lbl = QLabel("选择桌面伙伴")
        pet_lbl.setProperty("class", "input-label")
        self.pet_combo = ClearArrowComboBox()
        self.pet_combo.setMinimumHeight(42)
        for pack in discover_pet_packs():
            self.pet_combo.addItem(pack.name, pack.pet_id)
        pet_layout.addWidget(pet_lbl)
        pet_layout.addWidget(self.pet_combo)

        self.pet_bubble_check = QCheckBox("翻译时显示结果气泡")
        self.pet_bubble_check.setToolTip("主翻译窗口仍保留完整的双引擎结果")
        pet_layout.addWidget(self.pet_bubble_check)

        scale_header = QHBoxLayout()
        scale_lbl = QLabel("宠物大小")
        scale_lbl.setProperty("class", "input-label")
        self.pet_scale_value = QLabel("100%")
        self.pet_scale_value.setProperty("class", "card-desc")
        scale_header.addWidget(scale_lbl)
        scale_header.addStretch()
        scale_header.addWidget(self.pet_scale_value)
        self.pet_scale_slider = QSlider(Qt.Horizontal)
        self.pet_scale_slider.setRange(70, 140)
        self.pet_scale_slider.setSingleStep(5)
        self.pet_scale_slider.setPageStep(10)
        self.pet_scale_slider.setTickInterval(10)
        self.pet_scale_slider.valueChanged.connect(
            lambda value: self.pet_scale_value.setText(f"{value}%")
        )
        pet_layout.addLayout(scale_header)
        pet_layout.addWidget(self.pet_scale_slider)

        hint = QLabel("双击宠物打开翻译窗口；拖动可跨屏摆放；右键可快速管理。")
        hint.setProperty("class", "card-desc")
        hint.setWordWrap(True)
        pet_layout.addWidget(hint)

        card = self.create_card(
            "桌面伙伴",
            "宠物动作会跟随识图、翻译、失败与朗读状态变化。角色采用独立资源包，可随时替换。",
            pet_layout,
        )
        layout.addWidget(card)
        layout.addStretch()
        return page

    def _on_player_changed(self, index):
        if index == 1:
            from core.config import MPV_EXE, TOOL_DIR
            if not MPV_EXE.exists():
                QMessageBox.warning(self, "缺少 mpv", 
                                    f"未检测到 {MPV_EXE.name}。\n\n如需使用 mpv 播放器，请下载对应系统的 mpv，并将 {MPV_EXE.name} 放置在以下目录中：\n{TOOL_DIR}\n\n下载地址：https://mpv.io/installation/")
                self.player_combo.setCurrentIndex(0)

    def _load_current(self):
        config = load_app_config()
        self.screenshot_engine.setCurrentIndex(max(0, self.screenshot_engine.findData(config.get("SCREENSHOT_TRANSLATOR"))))
        from core.config import DEFAULT_CONFIG
        for key, box in self.options.items():
            box.setChecked(bool(config.get(key, False)))
        for key, spin in self.numbers.items():
            spin.setValue(config.get(key, DEFAULT_CONFIG[key]))
        self.key_input.setText(config.get("DOUBAO_API_KEY", ""))
        self.ep_input.setText(config.get("DOUBAO_MODEL_EP", ""))
        self.base_url_input.setText(config.get("AI_BASE_URL", "https://ark.cn-beijing.volces.com/api/v3"))
        
        use_local_tts = config.get("USE_LOCAL_TTS", True)
        self.tts_combo.setCurrentIndex(1 if use_local_tts else 0)

        ai_tts_provider = config.get("AI_TTS_PROVIDER", "edge")
        self.ai_tts_provider_combo.setCurrentIndex(1 if ai_tts_provider == "custom" else 0)
        self.tts_api_format_combo.setCurrentIndex(1 if config.get("TTS_API_FORMAT") == "chat" else 0)
        self.tts_key_input.setText(config.get("TTS_API_KEY", ""))
        self.tts_base_input.setText(config.get("TTS_BASE_URL", ""))
        self.tts_model_input.setText(config.get("TTS_MODEL", ""))
        self.tts_voice_input.setText(config.get("TTS_VOICE", ""))
        self.tts_style_input.setPlainText(config.get("TTS_STYLE", ""))
        
        player_engine = config.get("AUDIO_PLAYER", "pygame")
        self.player_combo.setCurrentIndex(1 if player_engine == "mpv" else 0)
        self.audio_output_combo.refresh_devices(config.get("AUDIO_OUTPUT_DEVICE") or "")
            
        theme = normalize_theme(config.get("THEME"))
        self.theme_group.button(THEME_ORDER.index(theme)).setChecked(True)
        
        # 加载快捷键
        show_hk = config.get("HOTKEY_SHOW", "Alt+Q")
        snip_hk = config.get("HOTKEY_SNIP", "Alt+E")
        self.hotkey_show_edit.setKeySequence(QKeySequence(show_hk))
        self.hotkey_snip_edit.setKeySequence(QKeySequence(snip_hk))

        self.pet_enabled_check.setChecked(bool(config.get("PET_ENABLED", True)))
        pet_index = self.pet_combo.findData(config.get("PET_ID", "lihua"))
        self.pet_combo.setCurrentIndex(max(0, pet_index))
        self.pet_bubble_check.setChecked(bool(config.get("PET_BUBBLE_ENABLED", True)))
        self.pet_scale_slider.setValue(max(70, min(140, int(config.get("PET_SCALE", 100)))))
        
        # Apply theme immediately on load
        self.preview_theme(self.theme_group.checkedId())

    def preview_theme(self, index):
        if self.isVisible():
            self.theme_group.button(index).setFocus()
        theme_name = THEME_ORDER[index]
        palette = theme_palette(theme_name)
        bg_main = palette["settings_bg"]
        bg_sidebar = palette["settings_sidebar"]
        bg_card = palette["settings_card"]
        text_main = palette["text"]
        text_desc = palette["muted"]
        sidebar_text = palette["sidebar_text"]
        border_col = palette["border"]
        input_bg = palette["settings_input"]
        input_border = palette["settings_input_border"]
        list_hover = palette["settings_hover"]
        list_selected = palette["primary"]
        list_sel_text = "#FFFFFF"
        btn_bg = palette["settings_button"]
        btn_hover = palette["settings_button_hover"]
        btn_text = palette["settings_button_text"]
        primary_bg = palette["primary"]
        primary_hover = palette["primary_hover"]
        divider_col = palette["divider"]
        for combo in self.findChildren(ClearArrowComboBox):
            combo.set_arrow_color(text_desc)
        radius = palette["control"]
        self.setStyleSheet(f"""
            QDialog {{
                background-color: {bg_main};
                color: {text_main};
                font-family: 'Segoe UI', 'Microsoft YaHei';
            }}
            
            QFrame#sidebarPanel {{
                background-color: {bg_sidebar};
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
            QListWidget#sidebar::item {{
                color: {sidebar_text};
                padding: 8px 12px;
                margin: 3px 0;
                border-radius: {min(radius, 11)}px;
                font-size: 13px;
                font-weight: 600;
            }}
            QListWidget#sidebar::item:hover {{
                background-color: {list_hover};
            }}
            QListWidget#sidebar::item:selected {{
                background-color: {list_selected};
                color: {list_sel_text};
                font-weight: 700;
            }}
            
            QToolButton#themeChoice {{
                background: {bg_card}; color: {text_main}; font-size: 12px;
                border: 1px solid {border_col}; border-radius: {radius}px;
            }}
            QToolButton#themeChoice:hover {{ background: {list_hover}; }}
            QToolButton#themeChoice:checked {{
                background: {list_hover}; border: 2px solid {primary_bg}; font-weight: 600;
            }}
            QToolButton#themeChoice:focus:!checked {{ border: 1px dashed {text_desc}; }}
            /* Right Area */
            QWidget#rightWidget {{
                background-color: {bg_main};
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
                background-color: {bg_card};
                border: 1px solid {border_col};
                border-radius: {radius + 3}px;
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
            QSpinBox {{
                background: {input_bg}; color: {text_main}; border: 1px solid {input_border};
                border-radius: 6px; padding: 5px 8px; font-size: 13px;
            }}
            QLineEdit, QTextEdit, QComboBox, QKeySequenceEdit {{
                background-color: {input_bg};
                color: {text_main};
                border: 1px solid {input_border};
                border-radius: {min(radius, 11)}px;
                padding: 8px 12px;
                font-size: 13px;
                selection-background-color: {primary_bg};
            }}
            QLineEdit:focus, QTextEdit:focus, QComboBox:focus, QKeySequenceEdit:focus {{
                border: 1px solid {primary_bg};
            }}
            QComboBox::drop-down {{
                background-color: {btn_bg};
                border: none;
                border-left: 1px solid {input_border};
                border-top-right-radius: {min(radius, 11) - 1}px;
                border-bottom-right-radius: {min(radius, 11) - 1}px;
                width: 38px;
            }}
            QCheckBox {{
                color: {text_main};
                font-size: 13px;
                spacing: 9px;
                min-height: 28px;
            }}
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
            QComboBox::drop-down:hover {{
                background-color: {btn_hover};
            }}
            QComboBox::down-arrow {{
                image: none;
                width: 0;
                height: 0;
            }}
            QComboBox QAbstractItemView {{
                background-color: {bg_card};
                color: {text_main};
                border: 1px solid {input_border};
                border-radius: {min(radius, 11)}px;
                outline: none;
                padding: 5px;
                selection-background-color: {primary_bg};
                selection-color: white;
            }}
            QComboBox QAbstractItemView::item {{
                min-height: 32px;
                padding: 4px 9px;
            }}
            
            /* Button styling */
            QPushButton {{
                background-color: {btn_bg};
                color: {btn_text};
                border: 1px solid {input_border};
                border-radius: {min(radius, 11)}px;
                padding: 8px 20px;
                font-size: 13px;
                font-weight: 600;
            }}
            QPushButton:hover {{
                background-color: {btn_hover};
            }}
            QPushButton#saveBtn {{
                background-color: {primary_bg};
                color: white;
                border: none;
            }}
            QPushButton#saveBtn:hover {{
                background-color: {primary_hover};
            }}
            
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
            self.sidebar.setCurrentRow(0)
            QMessageBox.warning(self, "截图翻译", "选择 AI 翻译前，请填写 API Key 和模型名称或接入点。")
            (self.key_input if not self.key_input.text().strip() else self.ep_input).setFocus()
            return
        keys = [edit.keySequence().toString() for edit in (self.hotkey_show_edit, self.hotkey_snip_edit)]
        import re
        if keys[0] == keys[1] or not all(re.fullmatch(r"(?:(?:Alt|Ctrl|Shift)\+)*(?:[A-Z0-9]|F[1-9]|F1[0-2])", key) for key in keys):
            self.sidebar.setCurrentRow(3)
            QMessageBox.warning(self, "快捷键冲突", "请设置两个不同的快捷键，使用字母、数字或 F1 至 F12。")
            return
        theme_val = THEME_ORDER[self.theme_group.checkedId()]
        use_local_tts_val = (self.tts_combo.currentIndex() == 1)
        ai_tts_provider = "custom" if self.ai_tts_provider_combo.currentIndex() == 1 else "edge"
        new_config = {
            "SCREENSHOT_TRANSLATOR": engine,
            "DOUBAO_API_KEY": self.key_input.text().strip(),
            "DOUBAO_MODEL_EP": self.ep_input.text().strip(),
            "AI_BASE_URL": self.base_url_input.text().strip(),
            "THEME": theme_val,
            "USE_LOCAL_TTS": use_local_tts_val,
            "AI_TTS_PROVIDER": ai_tts_provider,
            "TTS_API_FORMAT": self.tts_api_format_combo.currentData(),
            "TTS_API_KEY": self.tts_key_input.text().strip(),
            "TTS_BASE_URL": self.tts_base_input.text().strip(),
            "TTS_MODEL": self.tts_model_input.text().strip(),
            "TTS_VOICE": self.tts_voice_input.text().strip(),
            "TTS_STYLE": self.tts_style_input.toPlainText().strip(),
            "AUDIO_PLAYER": "mpv" if self.player_combo.currentIndex() == 1 else "pygame",
            "AUDIO_OUTPUT_DEVICE": self.audio_output_combo.currentData(),
            "HOTKEY_SHOW": self.hotkey_show_edit.keySequence().toString(),
            "HOTKEY_SNIP": self.hotkey_snip_edit.keySequence().toString(),
            "PET_ENABLED": self.pet_enabled_check.isChecked(),
            "PET_ID": self.pet_combo.currentData() or "lihua",
            "PET_BUBBLE_ENABLED": self.pet_bubble_check.isChecked(),
            "PET_SCALE": self.pet_scale_slider.value(),
        }
        new_config.update({key: box.isChecked() for key, box in self.options.items()})
        for key, spin in self.numbers.items():
            new_config[key] = 0 if spin.specialValueText() and spin.value() == spin.minimum() else spin.value()
        merged_config = load_app_config()
        merged_config.update(new_config)
        if not save_app_config(merged_config):
            QMessageBox.warning(self, "保存失败", "无法写入配置文件，请检查目录权限和磁盘空间。")
            return
        if self.startup.isChecked() != self.was_started:
            from utils.startup import set_startup
            try:
                set_startup(self.startup.isChecked())
            except OSError:
                QMessageBox.warning(self, "启动项", "无法更新 Windows 启动项，其他设置已保存。")
                self.accept()
                return
        QMessageBox.information(self, "成功", "设置已保存，立即生效！")
        self.accept()
