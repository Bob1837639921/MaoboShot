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
from ui.screenshot_translation import (
    ScreenshotTranslationDialog, article_layout, draw_translation, list_font_sizes, translate_texts_batched,
)


AI = {"SCREENSHOT_TRANSLATOR": "ai", "DOUBAO_API_KEY": "test", "DOUBAO_MODEL_EP": "test-model"}


def reply(content):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])


class ScreenshotEngineTests(unittest.TestCase):
    @patch("ui.screenshot_translation.load_app_config", return_value=AI)
    @patch("ui.screenshot_translation.threading.Thread")
    def test_ai_preview_commits_together_and_keeps_original_clean(self, *_):
        from PySide6.QtCore import Qt
        dialog = ScreenshotTranslationDialog()
        self.addCleanup(dialog.close)
        dialog.setAttribute(Qt.WA_DontShowOnScreen)
        image = QImage(280, 120, QImage.Format_RGB32)
        image.fill(Qt.white)
        regions = (OcrRegion("Hello", (10, 5, 90, 22)), OcrRegion("World", (10, 40, 90, 22)))
        dialog.show_capture(image, regions, "Hello World")
        dialog._apply_result(dialog._job, 1, "世界")
        self.assertTrue(dialog.canvas.ai_waiting)
        self.assertEqual(dialog.canvas.progress, (1, 2))
        self.assertTrue(dialog.canvas.loading)
        self.app.processEvents()
        masked = dialog.canvas.grab().toImage()
        dialog._toggle_original(True)
        self.assertNotEqual(masked, dialog.canvas.grab().toImage())
        dialog._toggle_original(False)
        self.assertEqual(dialog.canvas.translated, image)
        self.assertFalse(dialog.canvas.results)
        self.assertNotIn("doubao", dialog._full_result())
        self.assertEqual(dialog.loading_bar.value(), 1)
        dialog._apply_result(dialog._job, 0, "你好")
        self.assertFalse(dialog.canvas.ai_waiting)
        self.assertFalse(dialog.canvas.loading)
        self.assertFalse(dialog._pulse_timer.isActive())
        self.assertEqual(dialog.canvas.results, {0: "你好", 1: "世界"})
        self.assertNotEqual(dialog.canvas.translated, image)
        self.assertEqual(dialog.canvas.original, image)
        dialog.show_capture(image, regions, "Hello World")
        dialog._apply_result(dialog._job, 0, "你好")
        done = []
        dialog.full_translation_finished.connect(done.append)
        dialog._open_full()
        dialog._apply_result(dialog._job, 1, "世界")
        self.assertIn("你好", done[0]["doubao"])
        self.assertIn("世界", done[0]["doubao"])

    def test_pinned_wheel_resizes_window_and_keeps_whole_image_visible(self):
        from PySide6.QtCore import QPoint, QPointF, QSize, Qt
        from PySide6.QtGui import QWheelEvent
        from PySide6.QtTest import QTest
        from ui.screenshot_translation import PinnedImageWindow

        image = QImage(120, 60, QImage.Format_RGB32)
        image.fill(Qt.red)
        image.setPixelColor(119, 59, Qt.blue)
        pin = PinnedImageWindow(image, QSize(360, 240))
        self.addCleanup(pin.close)
        pin.move(100, 100)
        pin.show()
        QApplication.processEvents()
        original = pin.geometry()
        for delta, size in [(120, QSize(432, 288)), (-120, original.size()), (-120, QSize(300, 200))]:
            pos = QPointF(pin.rect().center())
            wheel = QWheelEvent(pos, pin.mapToGlobal(pos), QPoint(), QPoint(0, delta),
                                Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
            QApplication.sendEvent(pin, wheel)
            self.assertEqual(pin.size(), size)
            self.assertEqual(pin.geometry().center(), original.center())
            area = pin.image_area.geometry()
            corner = area.center() + QPoint(area.width() // 2, area.width() // 4)
            self.assertGreater(pin.grab().toImage().pixelColor(corner).blue(), 100)
        QTest.mouseDClick(pin, Qt.LeftButton)
        self.assertEqual(pin.size(), original.size())

    def test_article_uses_one_size_for_long_lines_and_short_continuations(self):
        from PySide6.QtGui import QFont, QFontMetrics
        from PySide6.QtCore import Qt
        image = QImage(1200, 220, QImage.Format_RGB32)
        regions = [
            OcrRegion("Nuclear is back", (34, 39, 1100, 26)),
            OcrRegion("reactors.", (35, 76, 75, 21)),
            OcrRegion("According to the agency", (37, 135, 910, 30)),
        ]
        results = {0: "各国政府寻求清洁可靠的电力供应，" * 4, 1: "反应堆。", 2: "全球在建核反应堆共七十六座。"}
        layout = article_layout(regions, results, image)
        self.assertEqual([block[0] for block in layout.values()], [[0, 1], [2]])
        self.assertEqual(len({block[3] for block in layout.values()}), 1)
        self.assertGreaterEqual(layout[0][3], 20)
        self.assertTrue(layout[0][2].endswith("反应堆。"))
        for _, area, text, size in layout.values():
            font = QFont("Microsoft YaHei")
            font.setPixelSize(size)
            flags = int(Qt.TextWordWrap | Qt.TextWrapAnywhere)
            fitted = QFontMetrics(font, image).boundingRect(area.adjusted(1, 0, -1, 0), flags, text)
            self.assertLessEqual(fitted.height(), area.height())
        self.assertLess(layout[0][1].bottom(), layout[2][1].top())

    @patch("ui.screenshot_translation.google_translate_text")
    def test_google_mixed_scripts_do_not_share_source_detection(self, google):
        translations = {"Hello, world!": "你好世界！", "今日はいい天気ですね。": "今天天气很好。",
                        "만나서반갑습니다": "很高兴见到你", "Bonjour tout le monde.": "大家好。"}
        google.side_effect = lambda text, target: translations.get(text, text)
        self.assertEqual(translate_texts_batched(list(translations), "zh-CN"), translations)
        self.assertEqual(google.call_count, 4)

    @patch("ui.screenshot_translation.google_translate_text")
    def test_unchanged_short_sentences_retry_and_report_failure(self, google):
        google.side_effect = lambda text, target: "你好世界" if text == "Hello, world!" else text
        self.assertEqual(translate_texts_batched(["Hello, world!", "Bonjour tout le monde."], "zh-CN"),
                         {"Hello, world!": "你好世界", "Bonjour tout le monde.": ""})
        self.assertEqual(google.call_count, 3)

    @patch("ui.screenshot_translation.google_translate_text")
    def test_untranslated_sentence_retries_once_and_rejects_garbage(self, google):
        sentence = "Green said she had received an unexpected bill yesterday."
        google.side_effect = ["[[1]] 你好\n[[2]] " + sentence, "Spsal n h s s t u nq oe e e"]
        self.assertEqual(translate_texts_batched(["Hello", sentence], "zh-CN"),
                         {"Hello": "你好", sentence: ""})
        self.assertEqual(google.call_count, 2)
        google.assert_called_with(sentence, "zh-CN")

    def test_list_labels_share_size_despite_ocr_height_noise(self):
        regions = [OcrRegion("Title", (60, 0, 120, 28))]
        for i, height in enumerate((12, 14, 16, 19, 17)):
            regions.append(OcrRegion("Folder", (60 + i % 2, 54 + i * 28 - height // 2, 48, height)))
        self.assertEqual(list_font_sizes(regions), dict.fromkeys(range(1, 6), 17))

    def test_small_translation_uses_available_height_and_width(self):
        original = QImage(200, 40, QImage.Format_RGB32)
        original.fill(0xffffffff)
        image = original.copy()
        area = draw_translation(image, original, (5, 13, 30, 14), "本地发送")
        self.assertGreaterEqual(area.height(), 20)
        self.assertGreaterEqual(area.width(), 68)

    def test_label_expands_only_into_free_space_and_can_be_restored(self):
        from PySide6.QtGui import QPainter
        original = QImage(200, 32, QImage.Format_RGB32)
        original.fill(0xffffffff)
        for y in range(32):
            original.setPixel(85, y, 0xff000000)
        image = original.copy()
        area = draw_translation(image, original, (10, 8, 24, 14), "鼠标移动辅助", label_size=17)
        self.assertGreater(area.width(), 24)
        self.assertLess(area.right(), 85)
        self.assertNotEqual(image, original)
        painter = QPainter(image)
        painter.drawImage(area, original, area)
        painter.end()
        self.assertEqual(image, original)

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
    def test_ai_timeout_splits_once_and_preserves_completed_items(self, make):
        import httpx
        from openai import APITimeoutError

        def respond(**kwargs):
            self.assertEqual(kwargs["timeout"], 120)
            batch = json.loads(kwargs["messages"][1]["content"])
            if "line 0" in batch.values():
                raise APITimeoutError(request=httpx.Request("POST", "https://example.org"))
            return reply(json.dumps({key: "译文" + src for key, src in batch.items()}))

        create = make.return_value.chat.completions.create
        create.side_effect = respond
        published = Mock()
        texts = [f"line {i}" for i in range(10)]
        result = translate_texts_batched(texts, "zh-CN", ai_config=AI, on_result=published)
        self.assertCountEqual([len(json.loads(call.kwargs["messages"][1]["content"]))
                               for call in create.call_args_list], [8, 2, 4, 4])
        self.assertEqual(published.call_count, 10)
        self.assertEqual(result, {src: "" if i < 4 else "译文" + src for i, src in enumerate(texts)})

    @patch("ui.screenshot_translation.create_ai_client")
    def test_ai_long_region_reassembles_in_source_order(self, make):
        def respond(**kwargs):
            batch = json.loads(kwargs["messages"][1]["content"])
            self.assertLessEqual(sum(len(s) + 10 for s in batch.values()), 1200)
            return reply(json.dumps({key: "译" + src[0] for key, src in batch.items()}))

        make.return_value.chat.completions.create.side_effect = respond
        source = "a" * 1000 + ". " + "b" * 1000 + ". " + "c" * 900
        published = Mock()
        result = translate_texts_batched([source], "zh-CN", ai_config=AI, on_result=published)
        self.assertEqual(result, {source: "译a 译b 译c"})
        published.assert_called_once_with(source, "译a 译b 译c")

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
    @patch("ui.settings_window.SettingsNotice.information")
    @patch("ui.settings_window.SettingsNotice.warning")
    def test_legacy_default_validation_and_round_trip(self, warning, *_):
        self.addCleanup(config.invalidate_config_cache)
        with tempfile.TemporaryDirectory() as folder, patch.object(config, "CONFIG_FILE", Path(folder) / "config.json"):
            config.invalidate_config_cache()
            config.CONFIG_FILE.write_text('{"DOUBAO_API_KEY":"","DOUBAO_MODEL_EP":""}', encoding="utf8")
            dialog = SettingsWindow()
            self.assertEqual(dialog.screenshot_engine.currentData(), "google")
            self.assertEqual(dialog.translation_target.currentData(), "auto")
            dialog.translation_target.setCurrentIndex(dialog.translation_target.findData("ja"))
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
            self.assertEqual(reopened.translation_target.currentData(), "ja")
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
