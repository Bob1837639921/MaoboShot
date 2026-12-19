import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QApplication

from core.config import DEFAULT_CONFIG
from tests.test_minimal import PreviewWindow
from ui.selection_handler import highlight_html_with_candidates


class SelectionDisplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        settings = patch("ui.main_window.load_app_config", return_value=dict(DEFAULT_CONFIG))
        settings.start()
        self.addCleanup(settings.stop)
        self.w = PreviewWindow()
        self.w.setAttribute(Qt.WA_DontShowOnScreen)
        self.addCleanup(self.w.deleteLater)
        self.addCleanup(self.w.hide)
        self.helper = self.w.selection_helper
        self.w.show()

    def prepare(self, text, **results):
        self.w.input_edit.setPlainText(text)
        self.w._last_translated_text = self.w.current_text_for_speech = text
        self.w.update_translation(results)

    def select(self, word, last=False):
        editor = self.w.input_edit
        cursor = editor.textCursor()
        cursor.movePosition(QTextCursor.End if last else QTextCursor.Start)
        editor.setTextCursor(cursor)
        if last:
            from PySide6.QtGui import QTextDocument
            self.assertTrue(editor.find(word, QTextDocument.FindBackward))
        else:
            self.assertTrue(editor.find(word))
        return self.helper._selection_generation

    def test_second_match_survives_stream_and_stale_response(self):
        source = "🌐 He recommended it, then recommended it again."
        self.prepare(source, google="他建议一次，又建议一次。", doubao_loading=True)
        old = self.select("recommended")
        current = self.select("recommended", last=True)
        self.helper._apply_translation_result(old, "recommended", ("一次",))
        self.assertNotIn("<span", self.w.google_result_lbl.text())
        self.helper._apply_translation_result(current, "recommended", ("建议",))
        self.w.update_translation(dict(google="他建议一次，又建议一次。", doubao="建议之后再**建议**。"))
        self.assertIn("他建议一次，又<span", self.w.google_result_lbl.text())
        self.assertIn("建议之后再<b><span", self.w.ai_result_lbl.text())
        self.assertEqual(self.w.ai_result_lbl.text().count("<span"), 1)
        self.select("it again")
        self.assertNotIn("<span", self.w.google_result_lbl.text())
        self.assertNotIn("<span", self.w.ai_result_lbl.text())

    def test_full_selection_keeps_phonetic_and_markup(self):
        self.prepare("all words", google="甲\n乙", doubao="**甲**\n乙", phonetic="IPA")
        self.w.input_edit.selectAll()
        self.assertIn(">IPA</span>", self.w.ai_result_lbl.text())
        self.assertIn("<b><span", self.w.ai_result_lbl.text())
        self.assertIn("<br><span", self.w.google_result_lbl.text())
        self.assertFalse(self.helper._debounce_timer.isActive())

    def test_selection_uses_result_target_and_new_translation_cancels_it(self):
        self.prepare("Azure 服务", target="ja", google="Azure サービス", doubao="Azure サービス")
        generation = self.select("服务")
        with patch("ui.selection_handler._SELECTION_LOOKUP_EXECUTOR.submit") as submit:
            self.helper._start_pending_translation()
            self.assertEqual(submit.call_args.args[3], "ja")
        self.w.hide_results()
        self.helper._apply_translation_result(generation, "服务", ("サービス",))
        self.assertNotIn("<span", self.w.google_result_lbl.text())

    def test_visible_text_only(self):
        for body, term in (("微软Azure云", "Azure"), ("用C++写", "C++"),
                           ("AT&amp;T", "AT&T"), ("推<b>荐</b>", "推荐")):
            marked, hit = highlight_html_with_candidates(body, [term], "hl")
            self.assertTrue(hit, body)
            self.assertEqual(marked.replace('<span style="hl">', '').replace("</span>", ""), body)
        self.assertFalse(highlight_html_with_candidates('<div title="Azure">AzureX</div>', ["Azure"], "hl")[1])
