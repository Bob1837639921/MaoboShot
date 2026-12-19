import os
import tempfile
import threading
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
    def test_fixed_targets_and_invalid_config(self):
        for target in app_config.TRANSLATION_LANGUAGES:
            if target != "auto":
                config = {"TRANSLATION_TARGET": target}
                for source in ("中文", "Hello", "こんにちは"):
                    self.assertEqual(translator.choose_translation_target(source, config), target)
        self.assertEqual(app_config._merge_config({"TRANSLATION_TARGET": []})["TRANSLATION_TARGET"], "auto")
        self.assertEqual(translator.choose_translation_target("明日は晴れです", {}), "zh-CN")
        self.assertTrue(_region_needs_translation("Bonjour le monde", "en", automatic=False))
        self.assertTrue(_region_needs_translation("مرحبا", "ja"))
        self.assertFalse(_region_needs_translation("123.45", "ja"))

    @patch.object(translator, "load_app_config", return_value={"TRANSLATION_TARGET": "ja"})
    @patch.object(translator, "google_translate_text", return_value="こんにちは")
    def test_ai_and_google_use_selected_language(self, google, _):
        worker = translator.TranslatorWorker()
        self.addCleanup(worker.stop)
        worker.db_client = MagicMock()
        create = worker.db_client.chat.completions.create
        create.return_value = [SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="こんにちは"))])]
        results = []
        worker.finished_signal.connect(results.append)
        with patch.object(worker.executor, "submit", side_effect=lambda fn: fn()):
            worker.do_work("Bonjour le monde")
        google.assert_called_once_with("Bonjour le monde", "ja")
        self.assertIn("日语", create.call_args.kwargs["messages"][0]["content"])
        self.assertEqual(results[-1]["target"], "ja")
        create.return_value = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"1":"こんにちは"}'))])
        translator.translate_screenshot_batch(worker.db_client, "test", ["Hello"], "ja")
        self.assertIn("日语", create.call_args.kwargs["messages"][0]["content"])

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

    @patch.object(translator, "safe_google_translate", return_value="Google 完整译文")
    def test_text_translation_streams_while_google_completes(self, _):
        worker = translator.TranslatorWorker()
        self.addCleanup(worker.stop)
        worker.db_client = MagicMock()
        jobs, snapshots = [], []
        worker.finished_signal.connect(snapshots.append)

        def stream():
            for i, part in enumerate(("第一段", "\n", "第二段")):
                yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=part))])
                if i == 0:
                    jobs[1]()  # Google finishes while the AI stream is still open.

        worker.db_client.chat.completions.create.return_value = stream()
        with patch.object(worker.executor, "submit", side_effect=jobs.append):
            worker.do_work("First paragraph.\nSecond paragraph.")
            jobs[0]()
        self.assertEqual(snapshots[1]["doubao"], "第一段")
        self.assertTrue(snapshots[1]["doubao_loading"])
        self.assertEqual(snapshots[2]["google"], "Google 完整译文")
        self.assertFalse(snapshots[2]["google_loading"])
        self.assertEqual(snapshots[-1]["doubao"], "第一段\n第二段")
        self.assertFalse(snapshots[-1]["doubao_loading"])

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

    @patch("ui.main_window.load_app_config", return_value={"DISPLAY_MODE": "standard"})
    def test_stream_completion_shrinks_multiline_cards_after_long_translation(self, _):
        from PySide6.QtTest import QTest
        from ui.theme import THEME_ORDER
        from ui.ui_main_window import apply_window_theme

        class PreviewWindow(FloatingWindow):
            def _init_hotkeys(self): pass
            def _init_desktop_pet(self): pass
            def setup_tray(self): pass

        win = PreviewWindow()
        try:
            win.current_text_for_speech = "可以做一部分操作，具体边界如下"
            ai = "Some operations can be performed, but not the kind of control that takes over the entire desktop.\n\nThe specific boundaries are as follows:"
            google = "You can do some operations, but it is not the kind of control that takes over the entire desktop. The specific boundaries are as follows."
            for theme in THEME_ORDER:
                with self.subTest(theme=theme):
                    win.theme = theme
                    apply_window_theme(win, theme)
                    win.show()
                    win.update_translation(dict(doubao=ai * 15, google=google * 15))
                    QTest.qWait(50)
                    self.assertGreater(win.main_scroll.verticalScrollBar().maximum(), 0)
                    win.update_translation(dict(doubao=ai[:30], google=google, doubao_loading=True))
                    QTest.qWait(40)
                    win.update_translation(dict(doubao=ai, google=google))
                    QTest.qWait(60)
                    self.assertEqual(win.main_scroll.verticalScrollBar().maximum(), 0)
                    for label in (win.ai_result_lbl, win.google_result_lbl):
                        needed = label.heightForWidth(label.width())
                        self.assertGreaterEqual(label.height(), needed)
                        self.assertLess(label.height() - needed, label.fontMetrics().height() * 2)
        finally:
            win.shutdown()
            win.hide()

    @patch("ui.main_window.load_app_config", return_value={"DISPLAY_MODE": "standard"})
    def test_folding_releases_window_height(self, _):
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QPushButton

        class PreviewWindow(FloatingWindow):
            def _init_hotkeys(self): pass
            def _init_desktop_pet(self): pass
            def setup_tray(self): pass

        win = PreviewWindow()
        try:
            win.current_text_for_speech = "Sample"
            win.show()
            win.update_translation(dict(doubao="这里是第一行。\n这里是第二行。", google="示例"))
            QTest.qWait(80)
            before = win.height()
            input_pos = win.input_edit.pos()
            button = win.ai_card.findChild(QPushButton, "foldButton")
            button.click()
            folded = win.height()
            self.assertLess(folded, before)
            self.assertEqual(win.input_edit.pos(), input_pos)
            QTest.qWait(80)
            self.assertTrue(win.ai_result_lbl.isHidden())
            self.assertEqual(win.height(), folded)
            button.click()
            self.assertEqual(win.height(), before)
            self.assertEqual(win.input_edit.pos(), input_pos)
            QTest.qWait(80)
            self.assertFalse(win.ai_result_lbl.isHidden())
            self.assertEqual(win.height(), before)
        finally:
            win.shutdown()
            win.hide()

    def test_preview_zoom_keeps_pointer_anchor_and_resets_between_captures(self):
        from PySide6.QtCore import QPoint, QPointF, Qt
        from PySide6.QtGui import QWheelEvent
        from PySide6.QtTest import QTest
        dlg = ScreenshotTranslationDialog()
        try:
            image = QImage(900, 500, QImage.Format.Format_RGB32)
            image.fill(QColor("white"))
            dlg.begin_capture(1, image)
            self._app.processEvents()
            canvas = dlg.canvas
            pos = QPointF(canvas.rect().center()) + QPointF(60, 30)
            before = canvas._image_rect()
            wheel = QWheelEvent(pos, pos, QPoint(), QPoint(0, 120), Qt.NoButton,
                                Qt.NoModifier, Qt.NoScrollPhase, False)
            self._app.sendEvent(canvas, wheel)
            after = canvas._image_rect()
            self.assertGreater(after.width(), before.width())
            self.assertAlmostEqual((pos.x()-before.left())/before.width(),
                                   (pos.x()-after.left())/after.width())
            QTest.mousePress(canvas, Qt.LeftButton, pos=pos.toPoint())
            QTest.mouseMove(canvas, pos.toPoint() + QPoint(20, 0))
            QTest.mouseRelease(canvas, Qt.LeftButton, pos=pos.toPoint() + QPoint(20, 0))
            self.assertGreater(canvas._image_rect().left(), after.left())
            QTest.mouseDClick(canvas, Qt.LeftButton)
            self.assertEqual(canvas._image_rect(), before)
            self._app.sendEvent(canvas, wheel)
            dlg.close_button.click()
            self.assertIsNone(canvas.original)
            dlg.begin_capture(2, image)
            self.assertEqual(canvas._image_rect(), before)
        finally:
            dlg.close()

    @patch("ui.screenshot_translation.load_app_config", return_value={"SCREENSHOT_TRANSLATOR": "google"})
    @patch("ui.main_window.load_app_config", return_value={"DISPLAY_MODE": "standard"})
    def test_full_button_reuses_results_even_when_opened_early(self, *_):
        class TestWindow(FloatingWindow):
            def _init_hotkeys(self):
                pass

            def setup_tray(self):
                pass

            def _init_desktop_pet(self):
                pass

        window = TestWindow()
        preview = window._ensure_screenshot_preview()
        requested = []
        window.request_translation_signal.connect(requested.append)
        sample = QImage(300, 140, QImage.Format.Format_RGB32)
        sample.fill(QColor("white"))
        regions = (OcrRegion("File", (10, 5, 60, 22)), OcrRegion("42", (100, 5, 40, 22)),
                   OcrRegion("File", (10, 50, 60, 22)), OcrRegion("Edit", (10, 90, 60, 22)))
        source = "File 42\nFile\nEdit"
        try:
            for capture_id, early in enumerate((False, True), 1):
                window.show()
                window.close_btn.setFocus()
                window.close_btn.click()
                self.assertIs(window.focusWidget(), window.close_btn)
                preview.begin_capture(capture_id, sample)
                with patch("ui.screenshot_translation.threading.Thread"):
                    preview.start_region_translation(capture_id, regions, source)
                job = preview._job
                for index, value in [(2, "文件"), (1, "42"), (0, "文件")]:
                    preview._apply_result(job, index, value)
                if early:
                    preview.full_button.click()
                    self.assertTrue(window._last_results["google_loading"])
                    self.assertIn("文件", window._last_results["google"])
                preview._apply_result(job, 3, "编辑")
                if not early:
                    preview.full_button.click()
                self.assertIs(window.focusWidget(), window.input_edit)
                window._apply_worker_result({"google": "过期结果"})
                self.assertEqual(window.input_edit.toPlainText(), source)
                self.assertEqual(window._last_results["google"], "文件42\n文件\n编辑")
                self.assertFalse(window._last_results["google_loading"])
                self.assertTrue(window.google_copy_btn.isEnabled())
                self.assertTrue(window.ai_card.isHidden())
                self.assertEqual(requested, [])
                self.assertIsNone(preview.canvas.original)
        finally:
            window.shutdown()
            window.hide()

    @patch("ui.screenshot_translation.load_app_config", return_value={"SCREENSHOT_TRANSLATOR": "google"})
    @patch("ui.screenshot_translation.threading.Thread")
    def test_google_waits_for_layout_and_ignores_late_results_after_close(self, *_):
        dlg = ScreenshotTranslationDialog()
        sample = QImage(200, 90, QImage.Format.Format_RGB32)
        sample.fill(QColor("white"))
        try:
            regions = (OcrRegion("File", (5, 5, 60, 20)), OcrRegion("Edit", (5, 35, 60, 20)))
            dlg.show_capture(sample, regions, "File Edit")
            dlg._apply_result(dlg._job, 1, "编辑")
            self._app.processEvents()
            self.assertTrue(dlg.canvas.loading)
            self.assertEqual(dlg.canvas.translated, sample)
            self.assertFalse(dlg.canvas.results)
            self.assertFalse(dlg.canvas.drawn_rects)
            self.assertIn("1/2", dlg.status.text())
            dlg._apply_result(dlg._job, 0, "文件")
            self.assertFalse(dlg.canvas.loading)
            self.assertNotEqual(dlg.canvas.translated, sample)
            self.assertEqual(dlg.canvas.results, {0: "文件", 1: "编辑"})
            dlg.show_capture(sample, regions, "File Edit")
            job = dlg._job
            dlg._apply_result(job, 1, "编辑")
            dlg.close()
            self.assertIsNone(dlg.canvas.original)
            self.assertIsNone(dlg.canvas.translated)
            dlg.begin_capture(3, sample)
            dlg._apply_result(job, 0, "文件")
            self.assertEqual(dlg.canvas.results, {})
            self.assertEqual(dlg._finished_count, 0)
        finally:
            dlg.close()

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
                self.assertTrue(dlg.translated_button.isChecked())
                self.assertTrue(dlg.loading_bar.isHidden())
                self.assertEqual(dlg.canvas.overlay_text, "")
                self.assertTrue(dlg.full_button.isEnabled())

                # 切换原图时按钮文案与左侧状态应同步变化，切回时恢复
                dlg.original_button.setChecked(True)
                self.assertTrue(dlg.canvas.show_original)
                self.assertFalse(dlg.translated_button.isChecked())
                self.assertIn("当前显示原图", dlg.status.text())

                dlg.translated_button.click()
                self.assertFalse(dlg.canvas.show_original)
                self.assertTrue(dlg.translated_button.isChecked())
                self.assertEqual(dlg.status.text(), "翻译完成")
        finally:
            dlg.close()

    def test_handle_ocr_started_opens_preview_directly_without_showing_main_window(self):
        fake_preview = Mock()
        win = SimpleNamespace(
            pet=Mock(),
            _dismiss_window=Mock(),
            _ensure_screenshot_preview=lambda: fake_preview,
        )
        sample = QImage(40, 20, QImage.Format.Format_ARGB32)
        FloatingWindow.handle_ocr_started(win, 3, sample)

        win._dismiss_window.assert_called_once_with()
        win.pet.set_state.assert_called_once_with("ocr")
        fake_preview.begin_capture.assert_called_once_with(3, sample)


@unittest.skipUnless(os.name == "nt", "Windows desktop integration")
class SettingsInteractionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_speech_button_state_and_animation_lifetime(self):
        from PySide6.QtCore import Qt
        from ui.ui_main_window import SpeechButton
        from ui.theme import theme_palette
        button = SpeechButton()
        self.addCleanup(button.close)
        button.setAttribute(Qt.WA_DontShowOnScreen)
        button.set_theme(theme_palette("apple"))
        button.show()
        width = button.width()
        stop = Mock()
        button.clicked.connect(stop)
        for state in ("preparing", "connecting", "synthesizing", "playing"):
            button.set_status(state)
            self.assertTrue(button.timer.isActive())
            self.assertEqual(button.width(), width)
            self.assertEqual(button.accessibleName(), "停止朗读")
            self.assertFalse(button.grab().isNull())
        button.click()
        stop.assert_called_once()
        button.hide()
        self.assertFalse(button.timer.isActive())
        button.show()
        self.assertTrue(button.timer.isActive())
        button.set_status("reset")
        button.setText("朗读选中 · extraordinary")
        self.assertFalse(button.timer.isActive())
        self.assertEqual(button.text(), "朗读选中")
        self.assertIn("extraordinary", button.toolTip())

    def test_dismiss_during_stream_defers_results_until_reopened(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        class PreviewWindow(FloatingWindow):
            def _init_hotkeys(self): pass
            def _init_desktop_pet(self): self.pet = Mock(can_show_bubble=False)
            def _init_workers(self): pass
            def setup_tray(self): pass
            def nuke_activate_window(self): pass

        win = PreviewWindow()
        self.addCleanup(win.deleteLater)
        self.addCleanup(win.hide)
        requests = []
        win.request_translation_signal.connect(requests.append)
        for index in range(2):
            source = "A long selection with a delayed response. " * (100 + index)
            win.translate_selection(source)
            self.assertTrue(win.isVisible())
            win._copy_timer.start(50)
            if index:
                QTest.keyClick(win.input_edit, Qt.Key_Escape)
            else:
                win.close_btn.click()
            self.assertFalse(win._copy_timer.isActive())
            self.assertFalse(win._activation_timer.isActive())
            for loading in (True, False):
                result = dict(doubao="翻译中" if loading else "完整结果" * 200,
                              google="另一份翻译" * 100, doubao_loading=loading)
                win._apply_worker_result(result)
                QTest.qWait(80)
                self.assertFalse(win.isVisible())
                self.assertFalse(win._layout_settle_timer.isActive())
                self.assertTrue(win._result_pending)
            win.handle_show_window()
            self.assertTrue(win.isVisible())
            self.assertFalse(win._result_pending)
            self.assertIn(result["doubao"], win.ai_result_lbl.text())
            self.assertIn(result["google"], win.google_result_lbl.text())
            self.assertEqual(len(requests), index + 1)
            win.hide()

    @patch("ui.settings_window.list_audio_output_devices", return_value=[])
    def test_checkboxes_follow_preview_and_keep_native_input(self, _):
        from PySide6.QtCore import Qt, QPoint
        from PySide6.QtTest import QTest
        from ui.settings_window import SettingsWindow, ThemeCheckBox
        from ui.theme import THEME_ORDER, theme_palette
        dialog = SettingsWindow()
        self.addCleanup(dialog.reject)
        dialog.setAttribute(Qt.WA_DontShowOnScreen)
        dialog.sidebar.setCurrentRow(dialog.stacked_widget.indexOf(dialog.page_general))
        dialog.show()
        self.assertEqual(len(dialog.findChildren(ThemeCheckBox)), 12)
        check = dialog.options["CHECK_UPDATES"]
        check.setChecked(True)
        for index, theme in enumerate(THEME_ORDER):
            dialog.preview_theme(index)
            self.app.processEvents()
            image = check.grab().toImage()
            scale = image.devicePixelRatio()
            color = image.pixelColor(int(12 * scale), int((check.height() // 2 - 6) * scale))
            self.assertEqual(color, QColor(theme_palette(theme)["primary"]))
        QTest.mouseClick(check, Qt.LeftButton, pos=QPoint(12, check.height() // 2))
        self.assertFalse(dialog.options["UPDATE_PUSH"].isEnabled())
        QTest.keyClick(check, Qt.Key_Space)
        self.assertTrue(dialog.options["UPDATE_PUSH"].isEnabled())

    @patch("ui.settings_window.list_audio_output_devices", return_value=[])
    @patch("ui.main_window.load_app_config", return_value={"DISPLAY_MODE": "standard"})
    def test_minimized_settings_does_not_lock_main_or_lose_edits(self, *_):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest, QSignalSpy
        from PySide6.QtWidgets import QSystemTrayIcon
        from ui.tray_icon import ManboShotTrayIcon
        from utils import windows_desktop
        import ctypes

        class PreviewWindow(FloatingWindow):
            def _init_hotkeys(self): pass
            def _init_desktop_pet(self): pass
            def _init_workers(self): pass
            def setup_tray(self): pass
            def nuke_activate_window(self): pass

        win = PreviewWindow()
        win.show()
        source = "Anthropic carried out a record IPO in November, but trading got off to a rocky start."
        win.input_edit.setPlainText(source)
        win.current_text_for_speech = win._last_translated_text = source
        result = dict(doubao="首次公开募股后交易开局不顺。" * 5, google="上市后交易开局不利。" * 6)
        settled = QSignalSpy(win._layout_settle_timer.timeout)
        win.update_translation(result)
        self.assertTrue(settled.count() or settled.wait(2000))
        height = win.height()

        def assert_translation_intact():
            self.assertEqual(win.input_edit.toPlainText(), source)
            self.assertEqual(win.current_text_for_speech, source)
            self.assertEqual(win._last_translated_text, source)
            self.assertTrue(win.main_scroll.isVisible())
            self.assertIn(result["doubao"], win.ai_result_lbl.text())
            self.assertIn(result["google"], win.google_result_lbl.text())
            self.assertEqual(win.height(), height)

        QTest.mouseClick(win.settings_btn, Qt.LeftButton)
        dialog = win._settings_dialog
        try:
            assert_translation_intact()
            dialog.ep_input.setText("unsaved-test")
            QTest.mouseClick(dialog.minimize_button, Qt.LeftButton)
            QTest.qWait(100)
            self.assertTrue(dialog.isMinimized())
            self.assertIsNone(dialog.parentWidget())
            self.assertFalse(dialog.isModal())
            if self.app.platformName() == "windows":
                api = ctypes.windll.user32
                hwnd = int(dialog.winId())
                self.assertTrue(api.IsIconic(hwnd))
                self.assertFalse(api.GetWindow(hwnd, 4))  # GW_OWNER
                self.assertFalse(api.GetWindowLongW(hwnd, -20) & 0x80)  # WS_EX_TOOLWINDOW
                self.assertTrue(api.IsWindowEnabled(int(win.winId())))
            QTest.mouseClick(win.close_btn, Qt.LeftButton)
            self.assertFalse(win.isVisible())
            msg = ctypes.wintypes.MSG()
            msg.message = windows_desktop.WM_HOTKEY
            msg.wParam = windows_desktop.HOTKEY_ID_SHOW
            windows_desktop.handle_event(win, b"windows_generic_MSG", ctypes.addressof(msg))
            QTest.qWait(80)
            assert_translation_intact()
            QTest.mouseClick(win.settings_btn, Qt.LeftButton)
            self.assertIs(win._settings_dialog, dialog)
            self.assertFalse(dialog.isMinimized())
            self.assertEqual(dialog.ep_input.text(), "unsaved-test")
            assert_translation_intact()
            win.hide()
            ManboShotTrayIcon.on_tray_icon_activated(
                SimpleNamespace(window=win), QSystemTrayIcon.ActivationReason.DoubleClick)
            QTest.qWait(80)
            assert_translation_intact()
        finally:
            dialog.reject()
            win.hide()
            win.deleteLater()
        self.assertIsNone(win._settings_dialog)

    @patch("ui.settings_window.list_audio_output_devices", return_value=[])
    def test_shortcut_record_cancel_and_duplicate(self, _):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from ui.settings_window import SettingsWindow
        dialog = SettingsWindow()
        self.addCleanup(dialog.reject)
        dialog._load_shortcuts(app_config.DEFAULT_CONFIG)
        self.assertEqual(dialog.selection_mode.currentData(), "double_copy")
        dialog.selection_mode.setCurrentIndex(dialog.selection_mode.findData("shortcut"))
        edit = dialog.selection_edit
        edit.click()
        QTest.keyClick(edit, Qt.Key_T, Qt.ControlModifier | Qt.ShiftModifier)
        self.assertEqual(edit.value, "Ctrl+Shift+T")
        edit.click()
        QTest.keyClick(edit, Qt.Key_C, Qt.ControlModifier)
        self.assertTrue(edit.recording)
        QTest.keyClick(edit, Qt.Key_Escape)
        self.assertEqual(edit.value, "Ctrl+Shift+T")
        edit.finish(dialog.hotkey_show_edit.value)
        with patch("ui.settings_window.SettingsNotice.warning") as warning, patch("ui.settings_window.save_app_config") as save:
            dialog.save_settings()
            save.assert_not_called()
            self.assertEqual(warning.call_args.args[1], "快捷键不可用")


class ScreenshotBatchTranslationTests(unittest.TestCase):
    @patch("ui.screenshot_translation.google_translate_text")
    def test_slow_batch_does_not_block_other_regions(self, translate):
        ready = threading.Event()
        received = []
        def request(query, target):
            if query == "Last":
                return "末尾"
            if not ready.wait(2):
                return ""
            return query.replace("Item", "项目")

        def publish(src, dst):
            received.append((src, dst))
            if src == "Last":
                ready.set()

        translate.side_effect = request
        texts = [f"Item{i}" for i in range(20)] + ["Last"]
        result = translate_texts_batched(texts, "zh-CN", on_result=publish)
        self.assertEqual(received[0], ("Last", "末尾"))
        self.assertEqual(result["Item0"], "项目0")
        self.assertEqual(len(received), 21)
        self.assertEqual(translate.call_count, 2)

    @patch("ui.screenshot_translation.google_translate_text", return_value="[[1]] 文件")
    def test_cancel_after_first_result_skips_missing_item(self, translate):
        cancel = threading.Event()
        result = translate_texts_batched(["File", "Edit"], "zh-CN", cancel, lambda *_: cancel.set())
        self.assertEqual(result, {"File": "文件"})
        self.assertEqual(translate.call_count, 1)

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
    def test_continuous_corner_joins_and_small_controls(self):
        from PySide6.QtCore import QPointF, QRectF
        from ui.corners import continuous_path

        bounds = QRectF(3, 5, 100, 50)
        path = continuous_path(bounds, 20)
        self.assertEqual(path.boundingRect(), bounds)
        # At the start and end of a corner the first two control points
        # must lie on the straight edge, giving zero curvature there.
        self.assertEqual([path.elementAt(i).y for i in (1, 2, 3)], [5] * 3)
        self.assertEqual([path.elementAt(i).x for i in (5, 6, 7)], [103] * 3)
        small = QRectF(0, 0, 18, 12)
        self.assertEqual(continuous_path(small, 28).boundingRect(), small)
        header = continuous_path(bounds, 20, top_only=True)
        self.assertTrue(header.contains(bounds.bottomLeft() + QPointF(1, -1)))

    @patch("ui.settings_window.list_audio_output_devices", return_value=[])
    def test_settings_notice_tracks_preview_and_releases_shade(self, _):
        from PySide6.QtWidgets import QApplication, QLabel
        from PySide6.QtCore import Qt
        from ui.settings_window import SettingsWindow, SettingsNotice
        from ui.theme import THEME_ORDER, theme_palette

        app = QApplication.instance() or QApplication([])
        window = SettingsWindow()
        window.setAttribute(Qt.WA_DontShowOnScreen)
        window.show()
        self.addCleanup(window.close)
        for index, name in enumerate(THEME_ORDER):
            window.theme_group.button(index).click()
            window.sidebar.setCurrentRow(4)
            window.setFixedHeight(654)
            notice = SettingsNotice(window, "设置已保存", "新的偏好设置已生效。")
            notice.setAttribute(Qt.WA_DontShowOnScreen)
            notice.show()
            app.processEvents()
            self.assertTrue(window.shade.isVisible())
            self.assertEqual(window.shade.geometry(), window.rect())
            window.setFixedHeight(680)
            app.processEvents()
            self.assertEqual(window.shade.geometry(), window.rect())
            self.assertTrue(notice.windowFlags() & Qt.FramelessWindowHint)
            self.assertEqual(notice.grab().toImage().pixelColor(0, 0).alpha(), 0)
            for label in notice.findChildren(QLabel):
                self.assertEqual(label.palette().windowText().color().name(),
                                 theme_palette(name)["text"].lower())
            notice.accept()
            self.assertTrue(window.shade.isHidden())

    @patch("ui.settings_window.list_audio_output_devices", return_value=[])
    @patch("ui.settings_window.SettingsNotice.information")
    def test_theme_preview_cancel_and_save(self, *_):
        from PySide6.QtWidgets import QApplication
        from ui.settings_window import SettingsWindow
        from ui.theme import THEME_ORDER
        app = QApplication.instance() or QApplication([])
        self.addCleanup(app_config.invalidate_config_cache)
        with tempfile.TemporaryDirectory() as folder, patch.object(app_config, "CONFIG_FILE", Path(folder) / "config.json"):
            app_config.invalidate_config_cache()
            app_config.save_app_config({"THEME": "blueprint", "SCREENSHOT_TRANSLATOR": "google"})
            dialog = SettingsWindow()
            self.assertEqual(dialog.theme_group.checkedId(), THEME_ORDER.index("fluent"))
            dialog.theme_group.button(3).click()
            dialog.reject()
            self.assertEqual(app_config.load_app_config()["THEME"], "blueprint")
            for index, name in enumerate(THEME_ORDER):
                dialog = SettingsWindow()
                dialog.theme_group.button(index).click()
                dialog.save_settings()
                app_config.invalidate_config_cache()
                self.assertEqual(app_config.load_app_config()["THEME"], name)
                self.assertEqual(app_config.load_app_config()["SCREENSHOT_TRANSLATOR"], "google")
                self.assertEqual(SettingsWindow().theme_group.checkedId(), index)

    def test_selection_highlight_follows_active_and_migrated_themes(self):
        from ui.theme import THEME_ORDER, theme_palette, normalize_theme
        helper = SelectionTranslationHelper.__new__(SelectionTranslationHelper)
        for name in THEME_ORDER:
            helper.window = SimpleNamespace(theme=name)
            self.assertIn(theme_palette(name)["primary"], helper._span_style())
        self.assertEqual(normalize_theme("graphite"), "raycast")
        self.assertEqual(normalize_theme("blueprint"), "fluent")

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
