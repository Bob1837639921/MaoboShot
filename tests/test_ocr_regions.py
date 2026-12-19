import unittest
from unittest.mock import patch

import numpy as np
from core.ocr_engine import recognize_screenshot

from core.ocr_regions import OcrRegion, screenshot_regions


class ScreenshotRegionTests(unittest.TestCase):
    @patch("core.ocr_engine._script_recognizer")
    @patch("core.ocr_engine._recognize_screenshot")
    def test_recover_truncated_japanese_and_low_confidence_korean(self, recognize, recognizer):
        boxes = [[[22, y], [188, y], [188, y+20], [22, y+20]] for y in (24, 62)]
        recognize.return_value = [(boxes[0], "今", .95), (boxes[1], "h是尼Yh", .56)]
        recognizer.return_value.side_effect = [
            ([("今日はいい天気ですね。", .99), ("???", .32)], None),
            ([("???", .44), ("만나서반갑습니다", .99)], None),
        ]
        rows = recognize_screenshot(np.zeros((100, 200, 3), dtype=np.uint8))
        self.assertEqual([row[1] for row in rows], ["今日はいい天気ですね。", "만나서반갑습니다"])
        self.assertEqual([row[0] for row in rows], boxes)

    @patch("core.ocr_engine.get_ocr_engine")
    def test_corrects_zeros_only_in_numeric_groups(self, get_engine):
        box = [[20, 20], [120, 20], [120, 50], [20, 50]]
        get_engine.return_value.return_value = ([(box, "£4,0o0 and 4,ooo or 1,okay", .95)], None)
        rows = recognize_screenshot(np.zeros((60, 220, 3), dtype=np.uint8))
        self.assertEqual(rows[0][1], "£4,000 and 4,000 or 1,okay")

    @patch("core.ocr_engine.get_ocr_engine")
    def test_recovers_missing_and_garbled_lines_without_duplicating_good_rows(self, get_engine):
        image = np.zeros((180, 2000, 3), dtype=np.uint8)
        for y in (20, 80, 140):
            image[y:y + 16, 50:850:2] = 240
        image[:, 400:410] = 0
        image[:, 700:710] = 0
        good = [[70, 40], [870, 40], [870, 56], [70, 56]]
        bad = [[70, 100], [870, 100], [870, 116], [70, 116]]
        get_engine.return_value.return_value = ([(good, "First line " * 8, .99),
                                                  (bad, "Spsal n h s s t u nq oe e e", .51)], None)
        get_engine.return_value.text_rec.side_effect = [
            ([(word * 4, .97) for word in (label, "middle ", "end ")], None)
            for label in ("Second line ", "Third line ")
        ]
        rows = recognize_screenshot(image)
        self.assertEqual([row[1].split()[0] for row in rows], ["First", "Second", "Third"])
        self.assertEqual([row[0][0] for row in rows], [[70, 40], [70, 96], [70, 156]])

    @patch("core.ocr_engine.get_ocr_engine")
    def test_large_text_keeps_original_coordinates_and_retries_if_uncertain(self, get_engine):
        image = np.full((100, 300, 3), 255, dtype=np.uint8)
        image[20:60, 30:110] = 0
        box = [[50, 40], [130, 40], [130, 80], [50, 80]]
        engine = get_engine.return_value
        engine.return_value = ([(box, "Hello", 0.99)], None)
        self.assertEqual(recognize_screenshot(image)[0][0], box)
        self.assertEqual(engine.call_count, 1)
        self.assertEqual(engine.call_args.args[0].shape, (140, 340, 3))
        engine.side_effect = [
            ([(box, "Helo", 0.6)], None),
            ([([[2*x, 2*y] for x, y in box], "Hello", 0.99)], None),
        ]
        self.assertEqual(screenshot_regions(recognize_screenshot(image), 300, 100),
                         (OcrRegion("Hello", (30, 20, 80, 40)),))
        self.assertEqual(engine.call_args.args[0].shape, (280, 680, 3))

    @patch("core.ocr_engine.get_ocr_engine")
    def test_small_text_and_complex_edges_keep_upscaling(self, get_engine):
        engine = get_engine.return_value
        engine.return_value = (None, None)
        for start, end in [(10, 22), (0, 40)]:
            image = np.zeros((90, 300, 3), dtype=np.uint8)
            image[start:end, 10:80] = 255
            self.assertEqual(recognize_screenshot(image), [])
            self.assertEqual(engine.call_args.args[0].shape, (260, 680, 3))

    def test_removes_padding_clips_to_image_and_keeps_text_with_coordinates(self):
        rows = [
            ([[48, 54], [82, 54], [82, 64], [48, 64]], "second", 0.99),
            ([[16, 18], [42, 18], [42, 39], [16, 39]], (" first ", 0.99)),
            ([[0, 0], [12, 0], [12, 8], [0, 8]], "outside", 0.99),
            ([], "invalid", 0.99),
        ]
        self.assertEqual(screenshot_regions(rows, 58, 40), (
            OcrRegion("first", (0, 0, 22, 19)),
            OcrRegion("second", (28, 34, 30, 6)),
        ))
