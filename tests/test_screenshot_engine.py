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
