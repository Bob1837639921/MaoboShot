import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QImage

import core.config as config
from core.ocr_regions import OcrRegion
from core.pet_state import resolve_translation_state
from ui.settings_window import SettingsWindow
from ui.screenshot_translation import ScreenshotTranslationDialog, translate_texts_batched


AI = {"SCREENSHOT_TRANSLATOR": "ai", "DOUBAO_API_KEY": "test", "DOUBAO_MODEL_EP": "test-model"}


def reply(content):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])


class ScreenshotEngineTests(unittest.TestCase):
    def setUp(self):
        from ui.screenshot_translation import _ai_cache
        _ai_cache.clear()
        self.addCleanup(_ai_cache.clear)

    @patch("ui.screenshot_translation.google_translate_text", side_effect=TimeoutError)
    def test_timeout_does_not_expand_to_twenty_requests(self, google):
        texts = [f"line {n}" for n in range(20)]
        self.assertEqual(translate_texts_batched(texts, "zh-CN"), dict.fromkeys(texts, ""))
        google.assert_called_once()

    @patch("ui.screenshot_translation.create_ai_client")
    def test_cache_is_scoped_to_selected_model(self, make):
        create = make.return_value.chat.completions.create
        create.side_effect = [reply('{"1":"文件"}'), reply('{"1":"档案"}')]
        for model, expected in (("one", "文件"), ("one", "文件"), ("two", "档案")):
            cfg = dict(AI, DOUBAO_MODEL_EP=model)
            result = translate_texts_batched(["File"], "zh-CN", ai_config=cfg)
            self.assertEqual(result["File"], expected)
        self.assertEqual(create.call_count, 2)

    @patch("ui.screenshot_translation.load_app_config", return_value={"SCREENSHOT_TRANSLATOR": "ocr"})
    @patch("ui.screenshot_translation.threading.Thread")
    def test_engine_switch_keeps_edits_and_reuses_recognition(self, thread, _):
        dialog = ScreenshotTranslationDialog()
        self.addCleanup(dialog.close)
        image = QImage(260, 120, QImage.Format_RGB32)
        image.fill(0xffffffff)
        regions = (OcrRegion("Hello", (15, 15, 90, 25)),)
        dialog.show_capture(image, regions, "Hello")
        thread.assert_not_called()
        self.assertTrue(dialog.full_button.isHidden())
        dialog._switch_engine("google")
        dialog._apply_result(dialog._job, 0, "您好")
        dialog._replace_region(0, "你好")
        dialog._switch_engine("ocr")
        dialog._switch_engine("google")
        self.assertEqual(dialog._full_result()["google"], "你好")
        self.assertEqual(thread.call_count, 1)
        dialog._refresh_tools()
        self.assertTrue(dialog.bilingual.isEnabled())
        dialog._pin()
        pin, = dialog._pins
        dialog.close()
        self.assertTrue(pin.isVisible())
        pin.close()

    @patch("ui.live_translation.load_app_config", return_value={"SCREENSHOT_TRANSLATOR": "ocr"})
    def test_escape_stops_live_capture_and_discards_late_result(self, _):
        from ui.live_translation import LiveTranslation
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        live = LiveTranslation()
        live.show()
        live.button.click()
        pending = live.cancel
        self.assertTrue(live.timer.isActive())
        QTest.keyClick(live, Qt.Key_Escape)
        self.assertFalse(live.timer.isActive())
        self.assertFalse(live.hover.isActive())
        self.assertTrue(pending.is_set())
        live.receive(pending, "Old text", "过期结果")
        self.assertFalse(live.output.toPlainText())

    @patch("ui.screenshot_translation.load_app_config", return_value={"SCREENSHOT_TRANSLATOR": "google"})
    @patch("ui.screenshot_translation.google_translate_text", return_value="世界")
    def test_retry_only_failed_preserves_other_regions(self, google, _):
        dialog = ScreenshotTranslationDialog()
        self.addCleanup(dialog.close)
        image = QImage(260, 120, QImage.Format_RGB32)
        image.fill(0xffffffff)
        regions = (OcrRegion("Hello", (10, 5, 90, 22)), OcrRegion("World", (10, 40, 90, 22)))
        with patch("ui.screenshot_translation.threading.Thread") as thread:
            dialog.show_capture(image, regions, "Hello World")
            dialog._apply_result(dialog._job, 0, "你好")
            dialog._apply_result(dialog._job, 1, "")
            dialog._retry_failed()
            args = thread.call_args.kwargs["args"]
        dialog._translate_regions_worker(*args)
        google.assert_called_once_with("World", "zh-CN")
        self.assertEqual(dialog.canvas.results, {0:"你好", 1:"世界"})
        self.assertFalse(dialog._failed_regions)

    @patch("ui.live_translation.load_app_config", return_value={"SCREENSHOT_TRANSLATOR": "ocr"})
    def test_hover_title_close_detaches_pending_frame(self, _):
        from concurrent.futures import Future
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from ui.live_translation import LiveTranslation
        live = LiveTranslation()
        live.show()
        live.button.click()
        self.assertFalse(live.testAttribute(Qt.WA_QuitOnClose))
        live.pending = pending = Future()
        live.busy = True
        live.poll.start()
        token = live.cancel
        live.close()
        self.assertTrue(token.is_set())
        self.assertFalse(live.isVisible())
        self.assertFalse(any(t.isActive() for t in (live.timer, live.poll, live.hover)))
        pending.set_result((token, "old", "过期结果"))
        QTest.qWait(70)
        self.assertIsNone(live.pending)
        self.assertFalse(live.output.toPlainText())

    def test_merge_preserves_separate_paragraphs(self):
        from core.ocr_regions import merge_paragraphs
        lines = (OcrRegion("A sentence that", (10, 5, 240, 20)),
                 OcrRegion("continues here.", (10, 29, 190, 20)),
                 OcrRegion("New paragraph", (10, 53, 190, 20)))
        blocks = merge_paragraphs(lines)
        self.assertEqual(blocks[0], OcrRegion("A sentence that continues here.", (10, 5, 240, 44)))
        self.assertEqual(blocks[1], lines[2])

    @patch("ui.live_translation.load_app_config", return_value={"SCREENSHOT_TRANSLATOR": "google"})
    @patch("ui.live_translation.translate_texts_batched", return_value={"Hello": "你好"})
    @patch("ui.live_translation.recognize_screenshot", return_value=[([(1, 1), (90, 22)], "Hello")])
    def test_live_translation_skips_unchanged_text(self, ocr, translate, _):
        from ui.live_translation import LiveTranslation
        live = LiveTranslation()
        self.assertFalse(live.timer.isActive())
        image = QImage(100, 40, QImage.Format_RGB32)
        image.fill(0xffffffff)
        for i in range(2):
            from concurrent.futures import Future
            from ui.live_translation import _process_frame
            live.pending = Future()
            _process_frame(live.pending, image, live.cancel, live.source, live.engine, live.config)
            live._collect_frame()
        self.assertEqual(live.output.toPlainText(), "你好")
        translate.assert_called_once()
        live.close()
        self.assertTrue(live.cancel.is_set())

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    @patch("ui.settings_window.list_audio_output_devices", return_value=[])
    @patch("ui.settings_window.QMessageBox.information")
    @patch("ui.settings_window.QMessageBox.warning")
    def test_legacy_default_validation_and_round_trip(self, warning, *_):
        self.addCleanup(config.invalidate_config_cache)
        with tempfile.TemporaryDirectory() as folder, patch.object(config, "CONFIG_FILE", Path(folder) / "config.json"):
            config.invalidate_config_cache()
            config.CONFIG_FILE.write_text('{"DOUBAO_API_KEY":"","DOUBAO_MODEL_EP":""}', encoding="utf8")
            dialog = SettingsWindow()
            self.assertEqual(dialog.screenshot_engine.currentData(), "google")
            dialog.screenshot_engine.setCurrentIndex(1)
            dialog.save_settings()
            warning.assert_called_once()
            self.assertEqual(config.load_app_config()["SCREENSHOT_TRANSLATOR"], "google")
            dialog.key_input.setText("test")
            dialog.ep_input.setText("test-model")
            dialog.save_settings()
            config.invalidate_config_cache()
            reopened = SettingsWindow()
            self.assertEqual(reopened.screenshot_engine.currentData(), "ai")
            reopened.screenshot_engine.setCurrentIndex(0)
            reopened.save_settings()
            self.assertEqual(json.loads(config.CONFIG_FILE.read_text(encoding="utf8"))["SCREENSHOT_TRANSLATOR"], "google")

    @patch("ui.screenshot_translation.google_translate_text")
    @patch("ui.screenshot_translation.create_ai_client")
    def test_ai_dedup_and_missing_item_use_only_selected_model(self, make, google):
        create = make.return_value.chat.completions.create
        create.side_effect = [reply('{"2":"编辑","1":"文件"}'), reply('{"1":"视图"}')]
        result = translate_texts_batched(["File", "Edit", "File", "View"], "zh-CN", ai_config=AI)
        self.assertEqual(result, {"File": "文件", "Edit": "编辑", "View": "视图"})
        self.assertEqual(create.call_count, 2)
        self.assertEqual(create.call_args.kwargs["model"], "test-model")
        self.assertEqual(json.loads(create.call_args.kwargs["messages"][1]["content"]), {"1":"View"})
        google.assert_not_called()

    @patch("ui.screenshot_translation.google_translate_text")
    @patch("ui.screenshot_translation.create_ai_client")
    def test_invalid_ai_output_does_not_send_text_to_google(self, make, google):
        make.return_value.chat.completions.create.return_value = reply("bad response")
        error = Mock()
        self.assertEqual(translate_texts_batched(["File"], "zh-CN", ai_config=AI, on_error=error), {"File": ""})
        error.assert_called_once()
        google.assert_not_called()

    @patch("ui.screenshot_translation.load_app_config", return_value=AI)
    def test_ai_full_view_reuses_translation_and_pet_state(self, _):
        dlg = ScreenshotTranslationDialog()
        result = []
        dlg.full_translation_requested.connect(lambda text, data: result.append(data))
        try:
            img = QImage(160, 80, QImage.Format.Format_RGB32)
            img.fill(0xffffffff)
            with patch("ui.screenshot_translation.threading.Thread"):
                dlg.show_capture(img, (OcrRegion("File", (2, 2, 60, 20)),), "File")
            dlg._apply_result(dlg._job, 0, "文件")
            dlg.full_button.click()
            self.assertEqual(result[0]["doubao"], "文件")
            self.assertFalse(result[0]["google_enabled"])
            self.assertEqual(resolve_translation_state(result[0]).state, "success")
        finally:
            dlg.close()
