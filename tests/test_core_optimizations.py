import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from PySide6.QtGui import QColor, QImage

import core.config as app_config
import core.translator as translator
import core.tts_engine as tts_engine
from build_exe import EXCLUDED_MODULES, prune_bundle
from core.ocr_regions import OcrRegion
from ui.main_window import FloatingWindow
from ui.screenshot_translation import (
    ScreenshotTranslationDialog,
    _region_needs_translation,
    translate_texts_batched,
)
from ui.selection_handler import SelectionTranslationHelper
from ui.snipping_widget import build_snipping_cursor, qimage_to_bgr_array


class ConfigResilienceTests(unittest.TestCase):
    def test_load_app_config_falls_back_to_defaults_on_permission_error(self):
        forbidden_path = Mock()
        forbidden_path.exists.side_effect = PermissionError("access denied")
        with patch.object(app_config, "CONFIG_FILE", forbidden_path):
            cfg = app_config.load_app_config()

        self.assertEqual(cfg["HOTKEY_SHOW"], app_config.DEFAULT_CONFIG["HOTKEY_SHOW"])
        self.assertEqual(cfg["HOTKEY_SNIP"], app_config.DEFAULT_CONFIG["HOTKEY_SNIP"])

    def test_user_data_dir_honors_env_override(self):
        with patch.dict(os.environ, {"MAOBOSHOT_DATA_DIR": r"D:\CustomData\ManboShot"}):
            self.assertEqual(app_config._user_data_dir(), Path(r"D:\CustomData\ManboShot"))


class TranslatorOptimizationTests(unittest.TestCase):
    def setUp(self):
        translator.google_translate_text.cache_clear()
        translator.reset_google_endpoint_preference()

    def tearDown(self):
        translator.google_translate_text.cache_clear()
        translator.reset_google_endpoint_preference()

    def test_endpoint_preference_promotes_healthy_fallback_endpoint(self):
        translator._record_working_google_endpoint(1)
        ordered = translator._ordered_google_endpoints()
        self.assertEqual([idx for idx, _ in ordered], [1, 0, 2])

    def test_superseded_ai_stream_closes_underlying_http_response(self):
        worker = translator.TranslatorWorker.__new__(translator.TranslatorWorker)
        worker._current_task_id = 0
        worker.model_ep = "test-model"
        worker.finished_signal = Mock()

        closed = {"called": False}

        class FakeStream:
            def __iter__(self_inner):
                chunk1 = SimpleNamespace(
                    choices=[SimpleNamespace(delta=SimpleNamespace(content="Hello "))]
                )
                yield chunk1
                # Simulate a newer translation arriving mid-stream
                worker._current_task_id = 99
                chunk2 = SimpleNamespace(
                    choices=[SimpleNamespace(delta=SimpleNamespace(content="world"))]
                )
                yield chunk2

            def close(self_inner):
                closed["called"] = True

        fake_client = MagicMock()
        fake_client.chat.completions.create.return_value = FakeStream()
        worker.db_client = fake_client

        # Run tasks synchronously instead of background pool for deterministic assertion
        class ImmediateExecutor:
            @staticmethod
            def submit(fn, *args, **kwargs):
                fn(*args, **kwargs)

        worker.executor = ImmediateExecutor()
        with patch.object(translator, "safe_google_translate", return_value="你好"):
            worker.do_work("Hello world")

        self.assertTrue(closed["called"])

    def test_phonetic_symbol_strips_surrounding_punctuation(self):
        with patch.object(translator, "HAS_IPA", True), \
             patch.object(translator, "_get_ipa_module", return_value=SimpleNamespace(convert=lambda s: "həˈloʊ" if s == "hello" else f"{s}*")):
            self.assertEqual(translator.phonetic_symbol("Hello!"), "/həˈloʊ/")

    def test_normalize_google_source_text_preserves_file_paths_commands_and_multiline_batches(self):
        cmd = "Yes, and always allow 'git add build_exe.py ui/main_window.py; git commit -m \"perf\"'"
        self.assertEqual(translator.normalize_google_source_text(cmd), cmd)
        batched = "[[1]] build_exe.py\n[[2]] up-to-date status"
        self.assertEqual(translator.normalize_google_source_text(batched), batched)


class SnippingDirectArrayConversionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls._app = QApplication.instance() or QApplication([])

    def test_qimage_to_bgr_array_handles_unaligned_width_and_swaps_rgb_to_bgr(self):
        # Width=5 guarantees 3*width=15 is not 4-byte aligned, testing stride safety
        img = QImage(5, 3, QImage.Format.Format_ARGB32)
        img.fill(QColor(220, 120, 40))
        img.setPixelColor(4, 2, QColor(10, 20, 30))

        bgr = qimage_to_bgr_array(img)
        self.assertEqual(bgr.shape, (3, 5, 3))
        self.assertTrue(bgr.flags["C_CONTIGUOUS"])
        # Top-left pixel (R=220, G=120, B=40) -> BGR [40, 120, 220]
        self.assertEqual(bgr[0, 0].tolist(), [40, 120, 220])
        # Bottom-right pixel (R=10, G=20, B=30) -> BGR [30, 20, 10]
        self.assertEqual(bgr[2, 4].tolist(), [30, 20, 10])

    def test_build_snipping_cursor_has_centered_hotspot_and_high_contrast_pixels(self):
        cursor = build_snipping_cursor(1.5)
        self.assertEqual(cursor.hotSpot().x(), 16)
        self.assertEqual(cursor.hotSpot().y(), 16)
        pm = cursor.pixmap()
        self.assertFalse(pm.isNull())
        qimg = pm.toImage()
        has_dark_halo = False
        has_bright_core = False
        for y in range(qimg.height()):
            for x in range(qimg.width()):
                c = qimg.pixelColor(x, y)
                if c.alpha() > 180:
                    lum = 0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue()
                    if lum < 30:
                        has_dark_halo = True
                    elif lum > 220:
                        has_bright_core = True
        self.assertTrue(has_dark_halo)
        self.assertTrue(has_bright_core)


class UnifiedScreenshotLoadingDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls._app = QApplication.instance() or QApplication([])

    def test_begin_capture_and_empty_ocr_and_completion_update_in_dialog_loading_state(self):
        dlg = ScreenshotTranslationDialog()
        try:
            sample = QImage(120, 60, QImage.Format.Format_ARGB32)
            sample.fill(QColor(255, 255, 255))

            dlg.begin_capture(7, sample)
            self.assertEqual(dlg.status.text(), "正在识别文字...")
            self.assertFalse(dlg.loading_bar.isHidden())
            self.assertIn("正在识别", dlg.canvas.overlay_text)
            self.assertTrue(dlg.retry_button.isHidden())
            self.assertFalse(dlg.full_button.isEnabled())

            dlg.show_ocr_empty(7)
            self.assertEqual(dlg.status.text(), "未识别到文字")
            self.assertTrue(dlg.loading_bar.isHidden())
            self.assertFalse(dlg.retry_button.isHidden())
            self.assertTrue(dlg.canvas.overlay_is_error)

            regions = (OcrRegion("Settings", (10, 10, 60, 24)),)
            with patch("ui.screenshot_translation.translate_texts_batched", return_value={"Settings": "设置"}):
                dlg.start_region_translation(7, regions, "Settings")
                # Apply emitted slot directly to verify final UI state deterministically
                dlg._apply_result(dlg._job, 0, "设置")
                self.assertEqual(dlg.status.text(), "翻译完成")
                self.assertEqual(dlg.original_button.text(), "查看原图 (Space)")
                self.assertTrue(dlg.loading_bar.isHidden())
                self.assertEqual(dlg.canvas.overlay_text, "")
                self.assertTrue(dlg.full_button.isEnabled())

                # 切换原图时按钮文案与左侧状态应同步变化，切回时恢复
                dlg.original_button.setChecked(True)
                self.assertTrue(dlg.canvas.show_original)
                self.assertEqual(dlg.original_button.text(), "查看译图 (Space)")
                self.assertIn("当前显示原图", dlg.status.text())

                dlg.original_button.setChecked(False)
                self.assertFalse(dlg.canvas.show_original)
                self.assertEqual(dlg.original_button.text(), "查看原图 (Space)")
                self.assertEqual(dlg.status.text(), "翻译完成")
        finally:
            dlg.close()

    def test_handle_ocr_started_opens_preview_directly_without_showing_main_window(self):
        fake_preview = Mock()
        win = SimpleNamespace(
            pet=Mock(),
            hide=Mock(),
            _ensure_screenshot_preview=lambda: fake_preview,
        )
        sample = QImage(40, 20, QImage.Format.Format_ARGB32)
        FloatingWindow.handle_ocr_started(win, 3, sample)

        win.hide.assert_called_once_with()
        win.pet.set_state.assert_called_once_with("ocr")
        fake_preview.begin_capture.assert_called_once_with(3, sample)


class ScreenshotBatchTranslationTests(unittest.TestCase):
    def test_region_needs_translation_skips_numbers_symbols_and_target_language(self):
        self.assertFalse(_region_needs_translation("2026-12-04 14:00", "zh-CN"))
        self.assertFalse(_region_needs_translation("100%", "zh-CN"))
        self.assertFalse(_region_needs_translation("已经是中文", "zh-CN"))
        self.assertFalse(_region_needs_translation("Already English", "en"))
        self.assertTrue(_region_needs_translation("Settings", "zh-CN"))
        self.assertTrue(_region_needs_translation("设置中心", "en"))

    @patch("ui.screenshot_translation.google_translate_text")
    def test_translate_texts_batched_combines_and_deduplicates_in_single_request(self, mock_translate):
        mock_translate.return_value = "[[1]] 文件\n[[2]] 编辑\n[[3]] 视图"

        mapping = translate_texts_batched(["File", "Edit", "File", "View"], "zh-CN")

        mock_translate.assert_called_once_with("[[1]] File\n[[2]] Edit\n[[3]] View", "zh-CN")
        self.assertEqual(mapping, {"File": "文件", "Edit": "编辑", "View": "视图"})

    @patch("ui.screenshot_translation.google_translate_text")
    def test_translate_texts_batched_falls_back_only_for_missing_indexed_items(self, mock_translate):
        def side_effect(query, _target):
            if "[[1]]" in query:
                # Simulate marker [[2]] dropped in batch response
                return "[[1]] 文件"
            return {"Edit": "编辑"}[query]

        mock_translate.side_effect = side_effect
        mapping = translate_texts_batched(["File", "Edit"], "zh-CN")

        self.assertEqual(mapping, {"File": "文件", "Edit": "编辑"})
        self.assertEqual(mock_translate.call_count, 2)

    def test_screenshot_regions_merges_close_same_line_fragments_but_keeps_badges_and_distant_buttons_separate(self):
        from core.ocr_regions import screenshot_regions

        rows = [
            ([[30, 30], [42, 30], [42, 48], [30, 48]], "3", 0.99),
            ([[50, 30], [150, 30], [150, 48], [50, 48]], "git commit -m", 0.98),
            ([[156, 30], [260, 30], [260, 48], [156, 48]], '"perf: optimize"', 0.99),
            ([[320, 30], [360, 30], [360, 48], [320, 48]], "Skip", 0.99),
        ]
        regions = screenshot_regions(rows, 400, 80)
        self.assertEqual(len(regions), 3)
        self.assertEqual(regions[0].text, "3")
        self.assertEqual(regions[1].text, 'git commit -m "perf: optimize"')
        self.assertEqual(regions[2].text, "Skip")


class ThemeHighlightAndTtsCacheTests(unittest.TestCase):
    def test_selection_highlight_uses_dark_contrast_for_graphite_and_signal_themes(self):
        helper = SelectionTranslationHelper.__new__(SelectionTranslationHelper)
        helper.window = SimpleNamespace(theme="graphite")
        self.assertIn("#ffffff", helper._span_style())

        helper.window = SimpleNamespace(theme="blueprint")
        self.assertIn("#1d4ed8", helper._span_style())

    def test_tts_memory_cache_hits_and_evicts_oldest_entry(self):
        tts_engine.clear_tts_audio_cache()
        try:
            with patch.object(tts_engine, "_TTS_CACHE_MAX_ENTRIES", 2):
                tts_engine._store_cached_tts_bytes("k1", b"audio-1")
                tts_engine._store_cached_tts_bytes("k2", b"audio-2")
                # Touch k1 so k2 becomes oldest
                self.assertEqual(tts_engine._get_cached_tts_bytes("k1"), b"audio-1")
                tts_engine._store_cached_tts_bytes("k3", b"audio-3")

                self.assertEqual(tts_engine._get_cached_tts_bytes("k1"), b"audio-1")
                self.assertIsNone(tts_engine._get_cached_tts_bytes("k2"))
                self.assertEqual(tts_engine._get_cached_tts_bytes("k3"), b"audio-3")
        finally:
            tts_engine.clear_tts_audio_cache()

    def test_build_excludes_and_prunes_unused_pythonwin_mfc_bundle(self):
        self.assertIn("pythonwin", EXCLUDED_MODULES)
        self.assertIn("win32ui", EXCLUDED_MODULES)
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp) / "ManboShot"
            pwin = bundle / "_internal" / "Pythonwin"
            pwin.mkdir(parents=True)
            (pwin / "mfc140u.dll").write_bytes(b"m" * 1024)
            freed = prune_bundle(bundle)
            self.assertEqual(freed, 1024)
            self.assertFalse(pwin.exists())


if __name__ == "__main__":
    unittest.main()
