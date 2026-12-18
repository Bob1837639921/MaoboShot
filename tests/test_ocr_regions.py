import unittest
from unittest.mock import patch

import numpy as np
from core.ocr_engine import recognize_screenshot

from core.ocr_regions import OcrRegion, screenshot_regions


class ScreenshotRegionTests(unittest.TestCase):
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
