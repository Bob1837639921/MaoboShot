import unittest
from unittest.mock import Mock, patch
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QImage

from core.config import DEFAULT_CONFIG
from core.ocr_regions import OcrRegion
from ui.main_window import FloatingWindow
from ui.screenshot_translation import ScreenshotTranslationDialog


class PreviewWindow(FloatingWindow):
    def setup_tray(self): pass
    def _init_hotkeys(self): pass
    def _init_workers(self): pass
    def nuke_activate_window(self): pass

    def _init_desktop_pet(self):
        self.pet = Mock(can_show_bubble=False)


class MinimalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.config = dict(DEFAULT_CONFIG, DISPLAY_MODE="minimal", MINIMAL_DISMISS=False)
        self.patch = patch("ui.main_window.load_app_config", return_value=self.config)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.w = PreviewWindow()
        self.w.setAttribute(Qt.WA_DontShowOnScreen)
        self.addCleanup(self.w.deleteLater)
        self.addCleanup(self.w.hide)
        self.m = self.w.mini

    def test_standard_motion_lifecycle(self):
        self.assertEqual(DEFAULT_CONFIG["DISPLAY_MODE"], "standard")
        self.config["DISPLAY_MODE"] = "standard"
        self.w.apply_theme()
        self.w.current_text_for_speech = "Example"
        self.w.handle_show_window()
        self.assertEqual(self.w.rise.startValue().y() - self.w.rise.endValue().y(), 5)
        button = self.w.translate_btn
        self.w.update_translation(dict(google_loading=True, doubao_loading=True))
        self.assertTrue(button.timer.isActive())
        self.assertEqual(button.text(), "翻译中")
        self.assertEqual(self.w.status_label.text(), "")
        for label in (self.w.ai_result_lbl, self.w.google_result_lbl):
            self.assertTrue(label.waiting)
            self.assertEqual(label.text(), "")
        self.w.update_translation(dict(google="例子", doubao_loading=True, doubao_retrying=True))
        self.assertTrue(self.w.ai_result_lbl.waiting)
        self.assertFalse(self.w.google_result_lbl.waiting)
        self.w.update_translation(dict(google="例子", doubao_loading=True, doubao="示"))
        self.assertFalse(self.w.ai_result_lbl.waiting)
        self.assertIn("示", self.w.ai_result_lbl.text())
        self.assertFalse(self.w.ai_copy_btn.isEnabled())
        self.assertIn("例子", self.w.google_result_lbl.text())
        self.w.hide()
        self.assertFalse(button.timer.isActive())
        self.w.show()
        self.assertTrue(button.timer.isActive())
        self.config["DISPLAY_MODE"] = "minimal"
        self.w.apply_theme()
        self.assertFalse(button.timer.isActive())
        self.config["DISPLAY_MODE"] = "standard"
        self.w.apply_theme()
        self.w.update_translation(dict(google="例子", doubao="示例"))
        self.assertFalse(button.timer.isActive())
        self.assertEqual(button.text(), "翻译")
        self.w.update_translation(dict(google="例子", doubao_error="超时"))
        self.assertEqual(self.w.status_label.text(), "部分失败")
        self.w.update_translation(dict(google_loading=True))
        self.assertEqual(self.w.status_label.text(), "")

    @patch("ui.main_window.stop_tts_playback")
    def test_selection_streams_sentences_manual_streams_fragments(self, _):
        self.config["DISPLAY_MODE"] = "standard"
        self.w.apply_theme()
        self.w.translate_selection("First sentence. Second sentence.")
        def stream(value):
            self.w._apply_worker_result(dict(doubao=value, doubao_loading=True, google="谷歌结果"))
        stream("第一")
        self.assertTrue(self.w.ai_result_lbl.waiting)
        self.assertIn("谷歌结果", self.w.google_result_lbl.text())
        stream("第一句。第二")
        self.assertEqual(self.w._last_results["doubao"], "第一句。")
        stream("第一句。第二句！3.14")
        self.assertEqual(self.w._last_results["doubao"], "第一句。第二句！")
        self.w._apply_worker_result(dict(doubao="第一句。第二句！3.14", google="谷歌结果"))
        self.assertIn("3.14", self.w.ai_result_lbl.text())
        self.w.on_translate_clicked()
        stream("第一")
        self.assertIn("第一", self.w.ai_result_lbl.text())

    @patch("ui.main_window.stop_tts_playback")
    def test_fold_applies_only_to_current_translation(self, _):
        from PySide6.QtWidgets import QPushButton
        self.config["DISPLAY_MODE"] = "standard"
        self.w.apply_theme()
        self.w.translate_selection("First")
        folds = [card.findChild(QPushButton, "foldButton") for card in (self.w.ai_card, self.w.google_card)]
        for start in (lambda: self.w.translate_selection("Second"),
                      lambda: self.w.translate_selection("Second"),
                      self.w.on_translate_clicked):
            for fold in folds:
                fold.click()
            self.w.update_translation(dict(doubao="结果", google="译文", target="zh-CN"))
            self.assertTrue(all(f.isChecked() for f in folds))
            start()
            self.assertTrue(all(not f.isChecked() and f.text() == "收起" for f in folds))
            self.assertFalse(self.w.ai_result_lbl.isHidden())
            self.assertFalse(self.w.google_result_lbl.isHidden())

    def test_header_hint_tracks_hover_and_hides_on_leave(self):
        from PySide6.QtCore import QEvent
        self.config["DISPLAY_MODE"] = "standard"
        self.w.apply_theme()
        self.w.show()
        hint = self.w.header_hint
        for button, title in ((self.w.snip_btn, "截图翻译"), (self.w.settings_btn, "设置")):
            self.app.sendEvent(button, QEvent(QEvent.Enter))
            self.assertTrue(hint.isHidden())
            QTest.qWait(320)
            self.assertTrue(hint.isVisible())
            self.assertEqual(hint.text(), title)
            self.app.sendEvent(button, QEvent(QEvent.Leave))
            self.assertTrue(hint.isHidden())

    def test_selection_switch_copy_and_restore(self):
        self.w.translate_selection("A short example.")
        self.w.update_translation(dict(doubao="示例", google="例子"))
        QTest.qWait(320)
        self.assertEqual(self.m.body.toPlainText(), "示例")
        self.assertTrue(self.w.container.isHidden())
        self.m.pin.click()
        QTest.qWait(200)
        self.assertEqual(self.m.progress, 1)
        group = self.m.copy.parentWidget()
        bounds = group.geometry()
        self.assertEqual(self.m.speak.geometry().center().y(), group.rect().center().y())
        self.assertEqual(self.m.copy.geometry().center().y(), group.rect().center().y())
        self.assertEqual(self.m.speak.x(), group.width() - self.m.copy.geometry().right() - 1)
        self.assertEqual(group.geometry().right(), self.m.card.geometry().right())
        self.m.google.click()
        self.assertEqual(self.m.body.toPlainText(), "例子")
        with patch("ui.minimal.QApplication.clipboard") as clip:
            QTest.mouseDClick(self.m.body.viewport(), Qt.LeftButton)
            clip.return_value.setText.assert_called_once_with("例子")
            self.app.processEvents()
            self.assertEqual(group.geometry(), bounds)
        self.m.original.click()
        self.assertIn("A short example.", self.m.body.toPlainText())
        self.m.compare_action.trigger()
        self.assertIn("示例", self.m.body.toPlainText())
        self.w.show_input()
        self.assertTrue(self.m.editing)
        self.m.back.click()
        self.assertFalse(self.m.editing)
        QTest.keyClick(self.m.body, Qt.Key_Escape)
        self.assertFalse(self.w.isVisible())
        self.w._apply_worker_result(dict(doubao="结果", google="新译文"))
        self.assertFalse(self.w.isVisible())
        self.w.handle_show_window()
        self.assertIn("新译文", self.m.body.toPlainText())

    @patch("ui.main_window.stop_tts_playback")
    def test_manual_input_stream_scroll_and_switch_back(self, _):
        requests = []
        self.w.request_translation_signal.connect(requests.append)
        self.w.show_input()
        self.m.body.setPlainText("Hello")
        QTest.keyClick(self.m.body, Qt.Key_Return)
        self.assertEqual(requests, ["Hello"])
        self.assertTrue(self.m.pulse.isActive())
        self.assertTrue(self.m.runner.isVisible())
        self.assertTrue(self.m.body.isHidden())
        self.assertLess(self.m.card.width(), self.m.width())
        self.m.keyboard = True
        self.m.refresh_tools()
        self.assertTrue(all(bar.isHidden() for bar in self.m.bars))
        self.assertEqual(self.m.progress, 0)
        self.w.update_translation(dict(doubao="你好", google="您好", phonetic="hello"))
        self.assertIn("Hello", self.m.body.toPlainText())
        self.assertFalse(self.m.pulse.isActive())
        self.assertTrue(self.m.runner.isHidden())
        self.assertTrue(self.m.body.isVisible())
        self.assertLess(self.m.card.width(), self.m.width())
        self.m.expand.setCurrentTime(120)
        self.assertGreater(self.m.card.width(), 116)
        self.assertLess(self.m.card.width(), self.m.width())
        self.assertEqual(self.m.card.geometry().center().x(), self.m.rect().center().x())
        QTest.qWait(210)
        self.assertTrue(self.m.veil.isHidden())
        self.assertEqual(self.m.card.width(), self.m.width())
        self.assertTrue(all(bar.isVisible() for bar in self.m.bars))
        self.w.update_translation(dict(doubao="长文" * 1500, google="您好"))
        QTest.qWait(50)
        self.assertGreater(self.m.body.verticalScrollBar().maximum(), 0)
        bar = self.m.body.verticalScrollBar()
        bar_left = bar.mapTo(self.m.card, bar.rect().topLeft()).x()
        self.assertEqual(self.m.card.width() - bar_left - bar.width(), 8)
        viewport = self.m.body.viewport()
        self.assertEqual(bar_left - viewport.mapTo(self.m.card, viewport.rect().topRight()).x() - 1, 11)
        self.config["DISPLAY_MODE"] = "standard"
        self.w.apply_theme()
        self.assertTrue(self.w.container.isVisible())
        self.assertFalse(self.m.isVisible())
        self.assertIn("长文", self.w.ai_result_lbl.text())
        self.config["DISPLAY_MODE"] = "minimal"
        self.w.apply_theme()
        self.assertIn("长文", self.m.body.toPlainText())
        self.assertEqual(requests, ["Hello"])

    def test_mode_switch_saves_and_restores_preferences(self):
        from ui.settings_window import SettingsWindow
        self.config["MINIMAL_SOURCE"] = True
        with patch("ui.settings_window.load_app_config", side_effect=lambda: self.config.copy()), \
             patch("ui.settings_window.save_app_config", side_effect=lambda data: self.config.update(data) or True), \
             patch("ui.settings_window.SettingsNotice.information"), \
             patch("ui.settings_window.list_audio_output_devices", return_value=[]):
            for enabled in (False, True):
                dialog = SettingsWindow()
                self.addCleanup(dialog.deleteLater)
                dialog.setAttribute(Qt.WA_DontShowOnScreen)
                dialog.accepted.connect(self.w.apply_theme)
                dialog.sidebar.setCurrentRow(1)
                dialog.show()
                self.app.processEvents()
                switch = dialog.minimal_switch
                self.assertEqual(switch.geometry().bottom(), switch.parentWidget().height() - 1)
                pref = dialog.options["MINIMAL_SOURCE"]
                self.assertEqual(switch.isChecked(), not enabled)
                self.assertEqual(pref.isVisible(), not enabled)
                QTest.mouseClick(switch, Qt.LeftButton)
                self.app.processEvents()
                self.assertTrue(switch.isVisible())
                self.assertEqual(pref.isVisible(), enabled)
                self.assertTrue(pref.isChecked())
                dialog.save_settings()
                self.assertEqual(self.config["DISPLAY_MODE"], "minimal" if enabled else "standard")
                self.assertEqual(self.w.minimal, enabled)
                self.assertEqual(self.w.container.isHidden(), enabled)

    def test_screenshot_header_and_space(self):
        with patch("ui.screenshot_translation.load_app_config", return_value=self.config), patch("ui.screenshot_translation.threading.Thread"):
            dialog = ScreenshotTranslationDialog()
            self.addCleanup(dialog.close)
            dialog.setAttribute(Qt.WA_DontShowOnScreen)
            image = QImage(320, 180, QImage.Format_RGB32)
            image.fill(Qt.white)
            dialog.show_capture(image, (OcrRegion("Hello", (30, 30, 90, 24)),), "Hello")
            dialog._apply_result(dialog._job, 0, "你好")
            dialog.setAttribute(Qt.WA_UnderMouse, False)
            dialog._refresh_header()
            QTest.qWait(350)
            self.assertEqual(dialog.header_opacity.opacity(), 0)
            bounds = dialog.canvas.geometry()
            QTest.keyClick(dialog, Qt.Key_Space)
            self.assertTrue(dialog.canvas.show_original)
            QTest.qWait(200)
            self.assertEqual(dialog.header_opacity.opacity(), 1)
            self.assertEqual(bounds, dialog.canvas.geometry())
