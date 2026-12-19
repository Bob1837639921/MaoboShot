from PySide6.QtWidgets import QSystemTrayIcon, QStyle, QApplication
from ui.corners import RoundedMenu, text_dialog
from PySide6.QtCore import Signal, QTimer
from PySide6.QtGui import QIcon, QAction
from core.version import VERSION
from core.config import ICON_PATH, load_app_config, logger, USER_DATA_DIR
import threading

class ManboShotTrayIcon(QSystemTrayIcon):
    checked_version = Signal(bool, object, str)
    release_hint = Signal()

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.setToolTip(f"ManboShot {VERSION}")
        
        icon_file = ICON_PATH / "icon.ico"
        if icon_file.exists():
            self.setIcon(QIcon(str(icon_file)))
        else:
            self.setIcon(self.window.style().standardIcon(QStyle.SP_ComputerIcon))
            
        self.activated.connect(self.on_tray_icon_activated)
        self.push_stop = None
        self.release_hint.connect(self.on_release_hint)
        self.available = None
        self.update_dialog = None
        self.notified = ""
        self.checking = False
        self.messageClicked.connect(self.open_available)
        self.update_timer = QTimer(self)
        self.update_timer.setInterval(6 * 60 * 60 * 1000)
        self.update_timer.timeout.connect(self.auto_check)
        self.setup_menu()
        self.show()
        self.checked_version.connect(self.report_update)
        self.configure_updates()

    def configure_updates(self):
        config = load_app_config()
        if self.push_stop:
            self.push_stop.set()
            self.push_stop = None
        if config.get("CHECK_UPDATES", True):
            if config.get("UPDATE_PUSH", False):
                from core.release_push import listen
                self.push_stop = threading.Event()
                threading.Thread(target=listen, args=(self.push_stop, self.release_hint.emit),
                                 name="release-hints", daemon=True).start()
            if not self.update_timer.isActive():
                self.update_timer.start()
                QTimer.singleShot(8000, self.auto_check)
        else:
            self.update_timer.stop()

    def on_release_hint(self):
        # GitHub's latest release endpoint can serve the previous response for 60 seconds.
        if self.update_timer.isActive():
            self.auto_check()
            QTimer.singleShot(75000, self.auto_check)

    def auto_check(self):
        if self.update_timer.isActive():
            self.check_update(True)

    def open_available(self):
        if self.update_dialog and self.update_dialog.isVisible():
            self.update_dialog.showNormal()
            self.update_dialog.raise_()
            self.update_dialog.activateWindow()
            return
        if not self.available:
            return
        from ui.update_dialog import UpdateDialog
        if self.update_dialog:
            self.update_dialog.deleteLater()
        self.update_dialog = UpdateDialog(self.available)
        self.update_dialog.install_started.connect(self.quit_application)
        self.update_dialog.later.connect(self.remind_later)
        self.update_dialog.skipped.connect(self.skip_version)
        self.update_dialog.show()
        self.update_dialog.raise_()
        self.update_dialog.activateWindow()

    def skip_version(self, version):
        from core.release_push import remember_skip
        try:
            remember_skip(USER_DATA_DIR, version)
            self.available = None
            self.update_action.setText(self.update_action_text())
            self.notified = version
        except OSError:
            self.showMessage("无法保存设置", "跳过版本未保存，请检查文件夹权限。")

    def remind_later(self):
        self.notified = ""

    def update_action_text(self):
        return f"更新到 {self.available.version}…" if self.available else "检查更新"

    def manual_update(self):
        if self.available:
            self.open_available()
        else:
            self.check_update()

    def check_update(self, quiet=False):
        if self.update_dialog and self.update_dialog.isVisible():
            if not quiet:
                self.open_available()
            return
        if self.checking:
            if not quiet:
                self.showMessage("ManboShot", "正在检查或下载更新，请稍候")
            return
        self.checking = True
        from core.updates import check_release

        def check():
            try:
                update = check_release()
                self.checked_version.emit(quiet, update, "")
            except Exception as error:
                logger.warning("版本检查失败 %s", type(error).__name__)
                self.checked_version.emit(quiet, None, "无法获取可验证的安装包，请检查网络或访问发布页。")
        threading.Thread(target=check, daemon=True).start()

    def report_update(self, quiet, update, message):
        self.checking = False
        if quiet and not self.update_timer.isActive():
            return
        if not update:
            if not message:
                message = f"当前版本 {VERSION}，没有更新的正式版。"
                self.available = None
                self.update_action.setText(self.update_action_text())
            if not quiet:
                self.showMessage("ManboShot · 检查更新", message)
            return
        from core.release_push import is_skipped
        if quiet and is_skipped(USER_DATA_DIR, update.version):
            return
        self.available = update
        self.update_action.setText(self.update_action_text())
        if not quiet:
            self.open_available()
        elif self.notified != update.version:
            self.notified = update.version
            self.showMessage(f"ManboShot {update.version} 已发布", "点击查看更新内容并下载新版本。")

    def about(self):
        from core.updates import RELEASES
        text_dialog(None, "关于 ManboShot",
                          f"<h2>ManboShot {VERSION}</h2><p>截图翻译 · 实时字幕 · 划词翻译</p>"
                          f"<p><a href='{RELEASES}'>查看正式发布版本</a></p>", rich=True)

    def setup_menu(self):
        self.tray_menu = RoundedMenu()
        
        config = load_app_config()
        show_str = config.get("HOTKEY_SHOW", "Alt+Q")
        snip_str = config.get("HOTKEY_SNIP", "Alt+E")
        
        show_action = QAction(f"显示主界面 ({show_str})", self)
        show_action.triggered.connect(lambda: self.window.handle_show_window())
        
        snip_action = QAction(f"截图翻译 ({snip_str})", self)
        snip_action.triggered.connect(lambda: self.window.start_snipping(retry=True))

        pet_enabled = bool(config.get("PET_ENABLED", True))
        pet_action = QAction("隐藏桌面宠物" if pet_enabled else "显示桌面宠物", self)
        pet_action.triggered.connect(self.window.toggle_pet_visibility)
        
        settings_action = QAction("⚙️ 设置", self)
        settings_action.triggered.connect(self.window.show_settings)
        
        quit_action = QAction("退出", self)
        quit_action.triggered.connect(self.quit_application)

        self.tray_menu.addAction(show_action)
        self.tray_menu.addAction(snip_action)
        from core.ocr_engine import HAS_OCR
        if HAS_OCR:
            self.tray_menu.addAction("翻译剪贴板图片", self.window.paste_image)
            self.tray_menu.addAction("实时区域字幕…", lambda: self.window.start_snipping(retry=True, live=True))
            self.tray_menu.addAction("鼠标跟随翻译…", lambda: self.window.start_live())
        self.tray_menu.addAction(pet_action)
        self.tray_menu.addSeparator()
        self.tray_menu.addAction(settings_action)
        self.update_action = self.tray_menu.addAction(self.update_action_text(), self.manual_update)
        self.tray_menu.addAction("关于 ManboShot", self.about)
        self.tray_menu.addAction(quit_action)
        
        self.setContextMenu(self.tray_menu)

    def quit_application(self):
        logger.info("托盘或更新程序请求退出")
        if self.push_stop:
            self.push_stop.set()
        if self.update_dialog:
            self.update_dialog.cancel.set()
        if getattr(self.window, "live", None):
            self.window.live.stop()
        QApplication.instance().quit()

    def on_tray_icon_activated(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self.window.handle_show_window()
