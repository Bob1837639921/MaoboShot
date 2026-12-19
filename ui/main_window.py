import os
import sys
import time
import html as html_utils
import re
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel, QTextEdit, QPushButton,
                               QFrame, QSystemTrayIcon, QMenu, QStyle, QApplication, QGraphicsDropShadowEffect)
from PySide6.QtCore import Qt, Signal, Slot, QTimer, QThread, QPropertyAnimation, QEasingCurve, QEvent, QPoint
from PySide6.QtGui import QImage, QKeySequence, QCursor, QAction, QIcon, QColor, QGuiApplication
from ui.theme import effective_theme, theme_palette
from ui.ui_main_window import Ui_FloatingWindow, apply_window_theme
from ui.desktop_pet import DesktopPetWindow
from ui.minimal import MinimalPanel

from core.config import ICON_PATH, TRANSLATION_LANGUAGES, logger, load_app_config
from core.tts_engine import play_voice_worker, stop_tts_playback
from core.translator import TranslatorWorker, phonetic_symbol, choose_translation_target
from ui.snipping_widget import SnippingWidget
from core.ocr_engine import HAS_OCR
from utils import desktop

_SENTENCE_END = re.compile(r"""(?:[。！？؟।!?]|\.(?=["'”’)\s]|$)|\n)["'”’」』）)]*""")


class FloatingWindow(QWidget, Ui_FloatingWindow):
    request_translation_signal = Signal(str)
    retry_ai_signal = Signal(str, str)
    show_window_signal = Signal()
    trigger_snipping_signal = Signal()
    tts_status_signal = Signal(str)

    def __init__(self):
        super().__init__()
        # 移除边框，保持置顶，工具窗口(不在任务栏显示)
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | desktop.WINDOW_TYPE)
        from ui.brand import app_icon
        self.setWindowIcon(app_icon())
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFocusPolicy(Qt.StrongFocus) 
        
        self.current_text_for_speech = ""
        self.drag_pos = None
        
        self._clipboard_suppress_until = 0
        self.last_clipboard_time = 0
        self.last_clipboard_text = ""
        self.is_playing_tts = False
        self._pet_bubble_for_current_translation = False
        self._screenshot_preview = None
        self._settings_dialog = None
        self._result_pending = False
        self._activation_timer = QTimer(self)
        self._activation_timer.setSingleShot(True)
        self._activation_timer.timeout.connect(self.nuke_activate_window)
        self._copy_timer = QTimer(self)
        self._copy_timer.setSingleShot(True)
        self._copy_timer.timeout.connect(self._process_clipboard)

        self._layout_settle_timer = QTimer(self)
        self._layout_settle_timer.setSingleShot(True)
        self._layout_settle_timer.setInterval(18)
        self._layout_settle_timer.timeout.connect(self._settle_window_layout)

        self.live = None
        self.setup_tray()
        self.tts_status_signal.connect(self.update_play_btn_status)

        if HAS_OCR:
            self.snipper = SnippingWidget()
            self.snipper.live_selected.connect(self.start_live)
            self._capture_timer = QTimer(self)
            self._capture_timer.setSingleShot(True)
            self._capture_timer.timeout.connect(self.snipper.start_capture)
            self.snipper.ocr_finished_signal.connect(self.handle_ocr_result)
            self.snipper.ocr_started_signal.connect(self.handle_ocr_started)

        self.setupUi(self)
        self.minimal = False
        self.mini = MinimalPanel(self)
        self.main_layout.addWidget(self.mini)
        self.mini.hide()
        self.rise = QPropertyAnimation(self, b"pos", self)
        self.rise.setDuration(175)
        self.rise.setEasingCurve(QEasingCurve.OutCubic)
        self.setAcceptDrops(HAS_OCR)
        self.input_edit.setAcceptDrops(False)
        self.input_edit.viewport().setAcceptDrops(False)
        QGuiApplication.styleHints().colorSchemeChanged.connect(self._system_theme_changed)
        self.apply_theme()
        self._init_workers()
        self._init_hotkeys()
        self._init_desktop_pet()

        # 移除之前的实时监控，改为安装事件过滤器监听 Enter 键
        self.input_edit.installEventFilter(self)
        
        from ui.selection_handler import SelectionTranslationHelper
        self.selection_helper = SelectionTranslationHelper(self)
        self.input_edit.selectionChanged.connect(self.selection_helper.handle_selection_changed)
        self.input_edit.selectionChanged.connect(self._sync_speech_controls)
        self.input_edit.textChanged.connect(self._sync_speech_controls)

    def _dismiss_window(self):
        if desktop.WINDOWS:
            self.hide()
        else:
            self.showMinimized()

    def hideEvent(self, event):
        self.rise.stop()
        self._activation_timer.stop()
        self._layout_settle_timer.stop()
        self._copy_timer.stop()
        self._selection_request = None
        self.last_clipboard_time = 0
        self.last_clipboard_text = ""
        if self.fade_anim.state() == QPropertyAnimation.Running:
            self.fade_anim.stop()
            self.setWindowOpacity(self.fade_anim.endValue())
        super().hideEvent(event)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.ActivationChange and getattr(self, "minimal", False) and not self.isActiveWindow():
            QTimer.singleShot(100, self, self._dismiss_inactive)

    def _dismiss_inactive(self):
        if (self.minimal and self.isVisible() and not self.isActiveWindow()
                and self.mini.config.get("MINIMAL_DISMISS", True)
                and not self.mini.pin.isChecked() and not self.mini.menu.isVisible()
                and self._settings_dialog is None and QApplication.activePopupWidget() is None
                and not self.mini.editing):
            self._dismiss_window()

    def focusNextPrevChild(self, next):
        if getattr(self, "minimal", False):
            self.mini.keyboard = True
            self.mini.refresh_tools()
        return super().focusNextPrevChild(next)

    def showEvent(self, event):
        super().showEvent(event)
        if self._result_pending:
            self.update_translation(self._last_results, notify_pet=False)

    def closeEvent(self, event):
        if not desktop.WINDOWS:
            QApplication.quit()
        super().closeEvent(event)

    def start_live(self, screen=None, rect=None):
        from ui.live_translation import LiveTranslation
        if self.live:
            self.live.stop()
            self.live.deleteLater()
        self.live = LiveTranslation(screen, rect)
        logger.info("打开实时翻译，模式=%s", "跟随" if rect is None else "区域")
        self.live.show()

    def paste_image(self):
        image = QApplication.clipboard().image()
        if image.isNull():
            self.tray_icon.showMessage("ManboShot", "剪贴板里没有图片")
            return False
        self.snipper.submit_image(image)
        return True

    def dragEnterEvent(self, event):
        data = event.mimeData()
        if data.hasImage() or (data.hasUrls() and data.urls()[0].isLocalFile()):
            event.acceptProposedAction()

    def dropEvent(self, event):
        data = event.mimeData()
        if data.hasImage():
            image = data.imageData()
            image = image.toImage() if hasattr(image, "toImage") else QImage(image)
        elif data.urls() and data.urls()[0].isLocalFile():
            image = QImage(data.urls()[0].toLocalFile())
        else:
            return
        if not image.isNull():
            event.acceptProposedAction()
            self.snipper.submit_image(image)

    def eventFilter(self, obj, event):
        if (HAS_OCR and obj is self.input_edit and event.type() == QEvent.KeyPress
                and event.matches(QKeySequence.Paste) and QApplication.clipboard().mimeData().hasImage()):
            return self.paste_image()
        if obj == self.input_edit and event.type() == QEvent.Type.KeyPress:
            if event.key() == Qt.Key.Key_Escape:
                self._dismiss_window()
                return True
            if event.key() == Qt.Key.Key_Return or event.key() == Qt.Key.Key_Enter:
                # 检查是否同时按下了 Shift (如果有 Shift 则是换行，不触发翻译)
                if not (event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
                    self.on_translate_clicked()
                    return True # 拦截事件，防止输入换行符
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self._dismiss_window()
            event.accept()
            return
        super().keyPressEvent(event)

    def on_translate_clicked(self):
        text = self.input_edit.toPlainText().strip()
        if text:
            # 🛡️ 核心优化：发起新查询前主动打断当前正在朗读的音频，防止旧音频重叠播放！
            stop_tts_playback()
            
            self._last_translated_text = text
            self.current_text_for_speech = text
            
            # 发起新查询前：清空旧的巨长翻译结果并收缩窗口
            self.hide_results()
            self._update_window_width(text)
            self.adjustSize()

            self._pet_bubble_for_current_translation = False
            self._show_translation_loading()
            self.pet.begin_translation(text, show_bubble=False)
            self.request_translation_signal.emit(text)

    def _update_window_width(self, text=""):
        if getattr(self, "minimal", False):
            return self.width()
        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        target_width = min(getattr(self, "custom_width", 0) or theme_palette(self.theme)["width"], screen.availableGeometry().width())
        self.setFixedWidth(target_width)
        return target_width

    def _expand_result_cards(self):
        for card in (self.ai_card, self.google_card):
            card.findChild(QPushButton, "foldButton").setChecked(False)

    def hide_results(self):
        self._sentence_stream = False
        if hasattr(self, "selection_helper"):
            self.selection_helper.cancel_pending()
        if getattr(self, "minimal", False):
            self.mini.begin()
        self._show_translation_workspace()
        self.mode_label.setText("自动识别语言")
        self.main_scroll.hide()
        self._expand_result_cards()
        self.main_scroll.setMinimumHeight(0)
        self.main_scroll.setMaximumHeight(16777215)
        self.play_btn.hide()
        self.ai_copy_btn.setEnabled(False)
        self.ai_copy_btn.show()
        self.ai_retry_btn.hide()
        self.google_copy_btn.setEnabled(False)
        self.ai_copy_btn.setText("复制")
        self.google_copy_btn.setText("复制")
        self.status_label.clear()
        self.translate_btn.set_busy(False)

    def _show_translation_workspace(self):
        self.ocr_panel.hide()
        self.input_edit.show()
        self.mode_label.show()
        self.translate_btn.show()

    def _show_translation_loading(self):
        ai_enabled = bool(getattr(getattr(self, 'worker', None), 'db_client', None))
        self.update_translation({
            "target": choose_translation_target(self.current_text_for_speech),
            "doubao": "",
            "google": "",
            "phonetic": None,
            "ai_enabled": ai_enabled,
            "doubao_loading": ai_enabled,
            "google_loading": True
        })

    def show_results(self):
        self._show_translation_workspace()
        self.main_scroll.show()
        ai_enabled = getattr(self, '_last_results', {}).get("ai_enabled", True)
        self.ai_card.setVisible(ai_enabled)
        self.google_card.setVisible(getattr(self, "_last_results", {}).get("google_enabled", True))

    def copy_result(self, source):
        results = getattr(self, '_last_results', {}) or {}
        key = "doubao" if source == "ai" else "google"
        text = (results.get(key, "") or "").strip()
        if not text:
            return

        QApplication.clipboard().setText(text)
        button = self.ai_copy_btn if source == "ai" else self.google_copy_btn
        button.setText("已复制")
        QTimer.singleShot(1200, lambda btn=button: btn.setText("复制"))

    def retry_ai_translation(self):
        if not self.input_edit.toPlainText().strip():
            return
        if not getattr(self, "_last_results", {}).get("google_enabled", True):
            self._ensure_screenshot_preview().open_text_only(self.input_edit.toPlainText(), "ai")
            return
        text = self.input_edit.toPlainText().strip()
        if (text != getattr(self, "_last_translated_text", "").strip()
                or self._last_results.get("target") != choose_translation_target(text)):
            self.on_translate_clicked()
            return
        self.ai_retry_btn.hide()
        self.retry_ai_signal.emit(text, self._last_results.get("google", ""))

    def _system_theme_changed(self, *_):
        if load_app_config().get("FOLLOW_SYSTEM"):
            self.apply_theme()

    def apply_theme(self):
        config = load_app_config()
        previous_mode = self.minimal
        self.minimal = config.get("DISPLAY_MODE") == "minimal"
        if previous_mode and not self.minimal and self.mini.editing:
            self.input_edit.setPlainText(self.mini.body.toPlainText())
        self.theme = effective_theme(config)
        self.custom_width = config.get("WINDOW_WIDTH", 0)
        self.custom_font_size = config.get("FONT_SIZE", 0)
        opacity = config.get("WINDOW_OPACITY", 100) / 100
        self.fade_anim.setEndValue(opacity)
        self.setWindowOpacity(opacity)
        apply_window_theme(self, self.theme)
        self.container.setVisible(not self.minimal)
        if self.minimal:
            if not self.main_scroll.isHidden() and self.mini.isHidden():
                self.mini.editing = False
            elif self.main_scroll.isHidden() and self.mini.isHidden():
                self.mini.body.setPlainText(self.input_edit.toPlainText())
            self.mini.configure(config, theme_palette(self.theme))
            if self.is_playing_tts:
                self.mini.speak.set_status(self.play_btn.status)
        self.mini.setVisible(self.minimal)
        if self.minimal:
            self.mini.fit()
        self._update_window_width()
        self.adjustSize()

        if getattr(self, "_last_results", None) and not self.main_scroll.isHidden():
            self.update_translation(self._last_results, notify_pet=False)

    def _init_workers(self):
        self.thread = QThread()
        self.worker = TranslatorWorker()
        self.worker.moveToThread(self.thread)
        self.request_translation_signal.connect(self.worker.do_work)
        self.retry_ai_signal.connect(self.worker.do_work)
        self.worker.finished_signal.connect(self._apply_worker_result)
        self.thread.start()

    @Slot(dict)
    def _apply_worker_result(self, results):
        # 手动发起新翻译时，加载状态会先替换截图结果。
        if "preview_id" not in getattr(self, "_last_results", {}):
            if self._sentence_stream and results.get("doubao_loading"):
                # Only expose finished sentences. The final snapshot includes any trailing fragment.
                text = results.get("doubao") or ""
                end = 0
                for match in _SENTENCE_END.finditer(text):
                    end = match.end()
                results = dict(results, doubao=text[:end].rstrip())
                if results == self._last_results:
                    return
            self._receive_translation(results)

    def _receive_translation(self, results):
        if self.isHidden() or self.isMinimized():
            # 流式回调只保留最新快照，用户再次显示主窗时再排版。
            self._last_results = results
            self._result_pending = True
            self._update_pet_result(results)
            return
        self.update_translation(results)

    def _init_hotkeys(self):
        desktop.bind(self)

    def _init_desktop_pet(self):
        self.pet = DesktopPetWindow()
        self.pet.open_main_requested.connect(self.handle_show_window)
        self.pet.settings_requested.connect(self.show_settings)
        self.pet.speak_requested.connect(self._play_pet_text)
        self.pet.visibility_changed.connect(lambda _visible: self.tray_icon.setup_menu())

    def _play_pet_text(self, text):
        if not text:
            return
        stop_tts_playback()
        self.pet.set_state("speaking")
        self.is_playing_tts = True
        import threading
        threading.Thread(
            target=play_voice_worker,
            args=(text, self.tts_status_signal),
            daemon=True,
        ).start()

    def toggle_pet_visibility(self):
        config = load_app_config()
        config["PET_ENABLED"] = not bool(config.get("PET_ENABLED", True))
        from core.config import save_app_config
        save_app_config(config)
        self.pet.reload_settings()

    def setup_tray(self):
        from ui.tray_icon import ManboShotTrayIcon
        self.tray_icon = ManboShotTrayIcon(self)

    def show_settings(self):
        from ui.settings_window import SettingsWindow
        if self._settings_dialog is None:
            dialog = SettingsWindow(registered_keys=getattr(self, "_registered_keys", None))
            dialog.accepted.connect(self._apply_saved_settings)
            dialog.finished.connect(self._settings_finished)
            self._settings_dialog = dialog
        dialog = self._settings_dialog
        dialog.showNormal()
        dialog.raise_()
        dialog.activateWindow()

    def _settings_finished(self):
        self._settings_dialog.deleteLater()
        self._settings_dialog = None
        if self.minimal:
            self.mini.refresh_tools()

    def _apply_saved_settings(self):
        self.selection_helper.cancel_pending()
        if self.live and self.live.isVisible():
            self.live.stop()
            self.tray_icon.showMessage("实时字幕已停止", "请重新打开字幕，以使用新设置。")
        # 保存并重启 worker 的客户端
        self.worker.reload_client()
        self._init_hotkeys()  # 重新初始化热键与 Placeholder
        self.tray_icon.setup_menu()  # 重新加载托盘菜单文案
        self.tray_icon.configure_updates()
        self.apply_theme()
        self.pet.reload_settings()

    def _ensure_screenshot_preview(self):
        if self._screenshot_preview is None:
            from ui.screenshot_translation import ScreenshotTranslationDialog
            self._screenshot_preview = ScreenshotTranslationDialog()
            self._screenshot_preview.full_translation_requested.connect(self._open_full_screenshot_translation)
            self._screenshot_preview.full_translation_finished.connect(self._finish_full_screenshot_translation)
            self._screenshot_preview.retry_snipping_requested.connect(lambda: self.start_snipping(retry=True))
        return self._screenshot_preview

    @Slot(int, object)
    def handle_ocr_started(self, capture_id, image):
        if hasattr(self, "pet"):
            self.pet.set_state("ocr")
        # 直接打开截图原位翻译结果窗并在其中展示识别/翻译 Loading，不再单独弹出主窗口的“正在识别截图”卡片
        self._dismiss_window()
        preview = self._ensure_screenshot_preview()
        preview.begin_capture(capture_id, image)

    @Slot(int, str, object, object)
    def handle_ocr_result(self, capture_id, text, image, regions):
        if capture_id != self.snipper.capture_id:
            return
        logger.info("截图 OCR 完成")

        # 若用户在 OCR 识别期间已手动关闭了预览窗，则静默结束，不再重新弹窗打扰
        if self._screenshot_preview is not None and not self._screenshot_preview.isVisible():
            if hasattr(self, "pet"):
                self.pet.set_state("idle")
            return

        if not text or not text.strip():
            if hasattr(self, "pet"):
                self.pet.set_state("error")
            if self._screenshot_preview is not None:
                self._screenshot_preview.show_ocr_empty(capture_id)
            return

        self.input_edit.blockSignals(True)
        self.input_edit.setPlainText(text)
        self.input_edit.blockSignals(False)
        if hasattr(self, "pet"):
            self.pet.set_state("idle")
        preview = self._ensure_screenshot_preview()
        if image is None or not regions:
            preview.open_text_only(text)
            return
        preview.start_region_translation(capture_id, regions, text)

    @Slot(str, dict)
    def _open_full_screenshot_translation(self, text, result):
        self.input_edit.setPlainText(text)
        self.current_text_for_speech = self._last_translated_text = text
        self._pet_bubble_for_current_translation = False
        self.hide_results()
        self.update_translation(result)
        self.handle_show_window(ignore_move=True)
        # 主窗隐藏时会记住最后操作的按钮，打开截图全文时明确回到原文。
        (self.mini if self.minimal else self.input_edit).setFocus(Qt.OtherFocusReason)

    @Slot(dict)
    def _finish_full_screenshot_translation(self, result):
        if getattr(self, "_last_results", {}).get("preview_id") == result["preview_id"]:
            self._receive_translation(result)

    def start_snipping(self, retry=False, live=False):
        if not HAS_OCR or self._capture_timer.isActive() or self.snipper.isVisible():
            return
        # 只有刚关闭可见窗口时才等待桌面刷新，避免截到自己的窗口。
        wait_for_hide = retry or self.isVisible() or (
            self._screenshot_preview is not None and self._screenshot_preview.isVisible()
        )
        self.snipper.capture_id += 1
        if self._screenshot_preview is not None:
            self._screenshot_preview.close()
        self._dismiss_window()
        self.snipper.live_requested = live
        self._capture_timer.start(200 if wait_for_hide else 0)

    def on_input_changed(self):
        text = self.input_edit.toPlainText().strip()
        if text and text != getattr(self, '_last_translated_text', ''):
            self._last_translated_text = text
            self.current_text_for_speech = text
            
            # 发起新查询前：清空旧的巨长翻译结果并收缩窗口
            self.hide_results()
            self._update_window_width(text)
            self.adjustSize()

            self._pet_bubble_for_current_translation = False
            self._show_translation_loading()
            self.pet.begin_translation(text, show_bubble=False)
            self.request_translation_signal.emit(text)

    def handle_clipboard_update(self, text, popup=True, ignore_move=False, pet_bubble=None):
        if not text: return

        if pet_bubble is None:
            pet_bubble = not popup and self.pet.can_show_bubble
        self._pet_bubble_for_current_translation = bool(pet_bubble)

        self._show_translation_workspace()
        
        self.input_edit.blockSignals(True)
        self.input_edit.setPlainText(text)
        self.input_edit.blockSignals(False)
        self.current_text_for_speech = text
        self._last_translated_text = text
        
        # 发起新查询前：清空旧的巨长翻译结果并收缩窗口
        self.hide_results()
        self._sentence_stream = True
        self._update_window_width(text)
        self.adjustSize()

        self._show_translation_loading()
        self.pet.begin_translation(
            text,
            show_bubble=self._pet_bubble_for_current_translation,
        )
        self.request_translation_signal.emit(text)
        if popup:
            self.handle_show_window(ignore_move=ignore_move)

    def show_input(self):
        if self.minimal:
            self.mini.edit()
        self.handle_show_window()

    def handle_show_window(self, ignore_move=False):
        if self.isMinimized():
            self.showNormal()
        self._clipboard_suppress_until = time.time() + 0.8
        
        # 唤起只恢复窗口，保留原文、翻译结果和卡片状态。
        pos = QCursor.pos()

        def apply_position_and_show():
            was_visible = self.isVisible()
            
            # 核心修复：如果窗口是隐藏状态，强制先以全透明模式 show() 出来，
            # 这样 Qt 的布局系统才能正确激活，后续的 adjustSize() 才能准确计算出缩小后的真实高度。
            if not was_visible:
                self.setWindowOpacity(0.0)
                self.show()

            if not was_visible or (not ignore_move and not (self.minimal and self.mini.pin.isChecked())):
                # 修复"位置会变"问题：使用函数刚被调用瞬间获取的鼠标位置，而不是延迟后的位置
                current_pos = pos
                
                # 获取鼠标当前所在的屏幕 (解决多屏幕弹窗强制飞回主屏幕的问题)
                from PySide6.QtGui import QGuiApplication
                screen = QGuiApplication.screenAt(current_pos)
                if not screen:
                    from PySide6.QtWidgets import QApplication
                    screen = QApplication.primaryScreen()
                screen_geometry = screen.availableGeometry()
                
                # 将窗口放置在鼠标右下角
                win_x = current_pos.x() + 15
                win_y = current_pos.y() + 15
                
                # 边界防溢出保护 (根据当前所在屏幕的边界计算)
                if win_x + self.width() > screen_geometry.right():
                    win_x = screen_geometry.right() - self.width() - 15
                if win_y + self.height() > screen_geometry.bottom():
                    win_y = screen_geometry.bottom() - self.height() - 15
                    
                self.move(win_x, win_y)
                
                if not was_visible:
                    self.rise.setStartValue(QPoint(win_x, win_y + (7 if self.minimal else 5)))
                    self.rise.setEndValue(QPoint(win_x, win_y))
                    self.rise.start()
                    self.fade_anim.start()
            else:
                self.show()
                
            self._activation_timer.start(50)

        # 移除 10ms 延迟，直接执行，防止鼠标移动导致位置偏移
        apply_position_and_show()
        if self.minimal:
            self.mini.fit()
            (self.mini.body if self.mini.editing else self.mini).setFocus(Qt.OtherFocusReason)
        elif not self.main_scroll.isHidden():
            # Reuse the settled layout on the same screen. A new result, theme or
            # different work area still needs a fresh height calculation.
            screen = QGuiApplication.screenAt(self.pos()) or QGuiApplication.primaryScreen()
            if getattr(self, "_result_work_area", None) != screen.availableGeometry():
                self._layout_settle_timer.start()
        elif self.input_edit.isVisible():
            self.input_edit.setFocus(Qt.ShortcutFocusReason)

    def nuke_activate_window(self):
        if not self.isVisible(): 
            return 
        self._clipboard_suppress_until = time.time() + 0.5
        desktop.focus(self)

    def _update_pet_result(self, results):
        if hasattr(self, "pet"):
            self.pet.update_translation(
                results, self.current_text_for_speech,
                show_bubble=self._pet_bubble_for_current_translation,
            )

    @Slot(dict)
    def update_translation(self, results, *, notify_pet=True):
        self._result_pending = False
        if not getattr(self, 'current_text_for_speech', ''):
            return
            
        if hasattr(self, "selection_helper") and results.get("preview_id") != getattr(self, "_last_results", {}).get("preview_id"):
            self.selection_helper.cancel_pending()
        self._last_results = results
        target = results.get("target") or choose_translation_target(
            getattr(self, "_last_translated_text", "") or self.current_text_for_speech)
        self.mode_label.setText("自动识别  →  " + TRANSLATION_LANGUAGES[target])
        if notify_pet:
            self._update_pet_result(results)
        
        doubao_raw = results.get("doubao", "") or ""
        doubao_error = results.get("doubao_error", "") or ""
        doubao_escaped = html_utils.escape(doubao_raw)
        doubao_escaped = re.sub(r'\*\*(.*?)\*\*', r'<b>\1</b>', doubao_escaped)
        doubao = doubao_escaped.replace("\n", "<br>")
        google = html_utils.escape(results.get("google", "") or "").replace("\n", "<br>")
        phonetic = html_utils.escape(results.get("phonetic", "") or "")
        
        doubao_loading = results.get("doubao_loading", False)
        doubao_retrying = results.get("doubao_retrying", False)
        google_loading = results.get("google_loading", False)
        ai_enabled = results.get("ai_enabled", True)
        is_loading = doubao_loading or google_loading

        self.translate_btn.set_busy(is_loading)
        if is_loading:
            self.status_label.clear()
        elif results.get("untranslated"):
            self.status_label.setText(f"{results['untranslated']} 处保留原文")
        elif doubao_error or (ai_enabled and not doubao_raw) or (results.get("google", "") or "").startswith("❌"):
            self.status_label.setText("部分失败")
        else:
            self.status_label.clear()
        
        # 智能动态音标：如果输入的是中文，没有生成音标，但翻译结果是简短的英文，提取英文的音标
        if not phonetic:
            google_raw_for_ipa = (results.get("google", "") or "").strip()
            raw_eng = (
                re.sub(r'\*\*(.*?)\*\*', r'\1', doubao_raw).strip()
                if (doubao_raw and not doubao_loading)
                else google_raw_for_ipa
            )
            if raw_eng and not raw_eng.startswith("❌") and len(raw_eng) < 35:
                resolved_ipa = phonetic_symbol(raw_eng)
                if resolved_ipa:
                    phonetic = html_utils.escape(resolved_ipa)

        placeholder = self.html_vars.get('placeholder')
        
        # AI 结果分立卡片渲染
        if not ai_enabled:
            self.ai_card.hide()
            self.ai_copy_btn.setEnabled(False)
            self.ai_retry_btn.hide()
            self._base_ai_html = ""
        else:
            self.ai_title_lbl.setText("AI 翻译")
            self.ai_card.show()
            
            ai_html = ""
            if phonetic:
                pb = self.html_vars.get('phonetic_bg', 'rgba(255,255,255,0.1)')
                pt = self.html_vars.get('phonetic_text', '#aaaaaa')
                ai_html += f"<div style='margin-bottom: 8px;'><span style='color:{pt}; font-size:12px; background-color: {pb}; padding: 2px 6px; border-radius: 4px;'>{phonetic}</span></div>"
            
            display_error = doubao_error
            if not doubao_loading and not doubao_raw and not display_error:
                display_error = "AI 未返回内容，请重试"

            waiting = doubao_loading and not doubao_raw.strip()
            if waiting:
                ai_html = ""
            elif doubao_loading and not self._sentence_stream:
                ai_html += f"<div>{doubao}<span style='color: {placeholder};'>&#9612;</span></div>"
            elif display_error:
                danger = self.html_vars.get('danger', '#DC2626')
                ai_html += f"<div style='color: {danger}; font-weight: 600;'>翻译失败</div>"
                ai_html += f"<div style='color: {placeholder}; margin-top: 4px;'>{html_utils.escape(display_error)}</div>"
            else:
                ai_html += f"<div>{doubao}</div>"
            
            self.ai_result_lbl.set_result(ai_html, waiting=waiting, retrying=doubao_retrying)
            self._base_ai_html = ai_html
            self.ai_copy_btn.setEnabled(bool(doubao_raw) and not doubao_loading)
            self.ai_copy_btn.setVisible(not bool(display_error))
            self.ai_retry_btn.setVisible(bool(display_error) and not is_loading)

        # Google 结果分立卡片渲染
        self.google_title_lbl.setText("Google 翻译")
        self.google_card.setVisible(results.get("google_enabled", True))
        self.main_scroll.show()
        
        waiting = google_loading and not (results.get("google") or "").strip()
        gg_html = "" if waiting else f"<div>{google}</div>"
        self.google_result_lbl.set_result(gg_html, waiting=waiting)
        self._base_google_html = gg_html
        google_raw = (results.get("google", "") or "").strip()
        self.google_copy_btn.setEnabled(
            bool(google_raw) and not google_raw.startswith("❌") and not google_loading
        )
        
        self.play_btn.show()
        if self.minimal:
            self.mini.receive(getattr(self, "_last_translated_text", "") or self.current_text_for_speech, results)
            return
        self.selection_helper.refresh()
        
        self._update_window_width()
        self._settle_window_layout()
        self._layout_settle_timer.start()

    def _fit_result_height(self):
        screen = QGuiApplication.screenAt(self.pos()) or QGuiApplication.primaryScreen()
        screen_geometry = screen.availableGeometry()
        self._result_work_area = screen_geometry
        self.layout().activate()
        # 状态标签清空或窗口尚未显示时，Qt 的布局几何可能暂时为空。
        # 从已固定的窗口宽度扣除各层边距，避免按 1px 宽度估算多行文本。
        width = self.width()
        for margins in (self.main_layout.contentsMargins(), self.container.contentsMargins(),
                        self.content_layout.contentsMargins(), self.scroll_layout.contentsMargins()):
            width -= margins.left() + margins.right()
        scrollbar = self.main_scroll.verticalScrollBar()
        if scrollbar.isVisible():
            width -= scrollbar.width()
        cards = [(card, label) for card, label in (
            (self.ai_card, self.ai_result_lbl), (self.google_card, self.google_result_lbl)
        ) if not card.isHidden()]
        height = self.scroll_layout.contentsMargins().top() + self.scroll_layout.contentsMargins().bottom()
        for card, label in cards:
            layout = card.layout()
            margins = layout.contentsMargins()
            line_width = max(1, width - margins.left() - margins.right() - 2 * card.frameWidth())
            height += margins.top() + margins.bottom() + 2 * card.frameWidth()
            height += layout.itemAt(0).sizeHint().height()
            if label.isHidden():
                continue
            height += layout.spacing()
            height += max(label.minimumHeight(), label.minimumSizeHint().height(), label.heightForWidth(line_width)) + 2
        height += self.scroll_layout.spacing() * max(0, len(cards) - 1)
        chrome = self.layout().minimumSize().height() - self.main_scroll.minimumHeight()
        max_scroll_height = min(720, max(115, screen_geometry.height() - max(240, chrome) - 36))
        target = min(max_scroll_height, height)
        if self.main_scroll.minimumHeight() != target or self.main_scroll.maximumHeight() != target:
            self.main_scroll.setFixedHeight(target)

    def _settle_window_layout(self):
        if self.minimal:
            self.mini.fit()
            return
        if not self.main_scroll.isHidden():
            self._fit_result_height()
            # 先同步 Qt 的最小高度约束，否则缩短内容后仍会沿用上一帧的窗口高度。
            self.content_layout.activate()
            self.layout().activate()
            self.resize(self.width(), self.layout().minimumSize().height())
        else:
            self.adjustSize()
        self._ensure_visible_on_screen()
        self.update()

    def _ensure_visible_on_screen(self):
        """翻译结果撑开窗口后，检查是否溢出屏幕底端或右端，如果溢出则自动上移/左移"""
        from PySide6.QtGui import QGuiApplication
        screen = QGuiApplication.screenAt(self.pos())
        if not screen:
            screen = QGuiApplication.primaryScreen()
        screen_geometry = screen.availableGeometry()

        current_x = self.x()
        current_y = self.y()
        win_width = self.width()
        win_height = self.height()

        new_x = current_x
        new_y = current_y

        # 防溢出：如果窗口底部超出屏幕底部，自动向上推
        if current_y + win_height > screen_geometry.bottom():
            new_y = screen_geometry.bottom() - win_height - 15
            
        # 防溢出：如果窗口右侧超出屏幕右侧，自动向左推
        if current_x + win_width > screen_geometry.right():
            new_x = screen_geometry.right() - win_width - 15
            
        # 兜底保护：不能超出屏幕左上角
        if new_x < screen_geometry.left():
            new_x = screen_geometry.left() + 15
        if new_y < screen_geometry.top():
            new_y = screen_geometry.top() + 15

        if new_x != current_x or new_y != current_y:
            self.rise.stop()
            self.move(new_x, new_y)

    def _resolve_speech_text(self) -> tuple[str, bool]:
        """返回 (待朗读文本, 是否来自鼠标框选)。优先取输入框选中文本，其次取输入框当前全文。"""
        if hasattr(self, "input_edit") and self.input_edit is not None:
            cursor = self.input_edit.textCursor()
            selected = cursor.selectedText().replace(" ", "\n").strip()
            if selected:
                return selected, True
            live_text = self.input_edit.toPlainText().strip()
            if live_text:
                return live_text, False
        fallback = (getattr(self, "current_text_for_speech", "") or "").strip()
        return fallback, False

    def _idle_play_btn_label(self) -> str:
        speech_text, is_selection = self._resolve_speech_text()
        if is_selection:
            preview = " ".join(speech_text.split())
            if len(preview) > 14:
                preview = preview[:13] + "…"
            return f"朗读选中 · {preview}" if preview else "朗读选中"
        return "朗读原文"

    def _sync_speech_controls(self):
        speech_text, _ = self._resolve_speech_text()
        if speech_text:
            self.current_text_for_speech = speech_text
        if not hasattr(self, "play_btn") or self.play_btn is None:
            return
        if not getattr(self, "is_playing_tts", False):
            self.play_btn.setText(self._idle_play_btn_label())
            self.play_btn.setEnabled(bool(speech_text))

    def update_play_btn_status(self, text):
        self.play_btn.set_status(text)
        if self.minimal:
            self.mini.speak.set_status(text)
            if text == "reset":
                self.mini.speak.setText("朗读")
        if text == "reset":
            speech_text, _ = self._resolve_speech_text()
            self.play_btn.setText(self._idle_play_btn_label())
            self.play_btn.setEnabled(bool(speech_text))
            self.is_playing_tts = False
            if hasattr(self, "pet"):
                self.pet.set_state("idle")
        else:
            # 播放中按钮文本提示打断操作，并保持 Enabled=True 允许点击打断
            self.play_btn.setEnabled(True)
            self.is_playing_tts = True
        if self.minimal:
            self.mini.refresh_tools()

    def play_audio(self):
        if getattr(self, "is_playing_tts", False):
            # 🛡️ 核心优化：若当前正在播放，点击按钮触发打断并停止朗读
            stop_tts_playback()
            return

        speech_text, _ = self._resolve_speech_text()
        if not speech_text:
            return
        self.current_text_for_speech = speech_text
        self.play_btn.setEnabled(False)
        self.pet.set_state("speaking")
        self.is_playing_tts = True
        import threading
        threading.Thread(
            target=play_voice_worker,
            args=(speech_text, self.tts_status_signal),
            daemon=True,
        ).start()

    def nativeEvent(self, eventType, message):
        desktop.handle_event(self, eventType, message)
        return super().nativeEvent(eventType, message)

    def _process_clipboard(self):
        if self._selection_mode != "double_copy":
            return
        text = desktop.clipboard_text()
        if not text:
            return

        current_time = time.time()
        time_since_last = current_time - self.last_clipboard_time

        if time_since_last <= 0.15:
            # 防抖：忽略单一复制动作产生的多次连续系统事件 (如浏览器复制通常会发两次)
            return


        # ⬇️ 双击唤醒逻辑
        if time_since_last <= 0.6 and text == self.last_clipboard_text:
            # 🛡️ 终极防御：防御第三方划词软件 (如词典) 拦截鼠标双击并偷偷恢复剪贴板造成的幽灵弹窗！
            # 如果是人类真实的双击 Ctrl+C，此时 Ctrl 键必定是按下的。如果没按，说明是后台脚本作祟，当作噪音直接忽略！
            if not getattr(self, '_ctrl_pressed_during_copy', False):
                self.last_clipboard_time = current_time
                return

            # 成功触发双击复制 (间隔 0.15 ~ 0.6秒，且内容一致)
            self.translate_selection(text)

            # 重置状态，防止快速按第三下时错误触发
            self.last_clipboard_time = 0
            self.last_clipboard_text = ""
        else:
            # 记录第一次复制的特征 (用于判定下一次是否是双击)
            # 注意：不再限制 text != _last_translated_text，允许用户对着刚才的文本重新双击呼出窗口
            self.last_clipboard_time = current_time
            self.last_clipboard_text = text

    def translate_selection(self, text):
        if (text != getattr(self, '_last_translated_text', '')
                or getattr(self, "_last_results", {}).get("target") != choose_translation_target(text)):
            # 文本是新的，触发网络翻译请求
            use_pet_bubble = self.pet.can_show_bubble
            self.handle_clipboard_update(
                text,
                popup=not use_pet_bubble,
                pet_bubble=use_pet_bubble,
            )
        else:
            # 再次划选同一段也展开卡片，但复用已有译文。
            self._expand_result_cards()
            if self.pet.can_show_bubble:
                self.pet.show_bubble()
            else:
                if self.minimal:
                    self.mini.show_result()
                self.handle_show_window()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.rise.stop()
            # 允许按住任意空白处拖拽
            self.drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event):
        if event.buttons() == Qt.LeftButton and self.drag_pos:
            self.move(event.globalPosition().toPoint() - self.drag_pos)
            event.accept()

    def mouseReleaseEvent(self, event):
        self.drag_pos = None

    @Slot()
    def shutdown(self):
        if hasattr(self, "selection_helper"):
            self.selection_helper.cancel_pending()
        if self._screenshot_preview is not None:
            self._screenshot_preview.close()
        if getattr(self, "live", None):
            self.live.stop()
        if hasattr(self, "snipper"):
            self._capture_timer.stop()
            self.snipper.capture_id += 1
            self.snipper.close()

        desktop.unbind(self)

        if hasattr(self, 'thread'):
            if hasattr(self, 'worker'):
                self.worker.stop()
            self.thread.quit()
            self.thread.wait()
        if hasattr(self, "pet"):
            self.pet.close()


