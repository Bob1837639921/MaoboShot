import importlib.util
import os
import re
import threading
from functools import lru_cache
from core.config import RESOURCE_DIR, logger

HAS_OCR = importlib.util.find_spec("rapidocr_onnxruntime") is not None
_ocr_instance = None
_ocr_lock = threading.Lock()

if not HAS_OCR:
    logger.warning("OCR 库未安装，截图功能不可用。")

def init_ocr_engine():
    """预加载/预热 OCR 引擎 (后台线程导入重型依赖并执行一次极小图推理预热 ONNX 算子)"""
    global _ocr_instance, HAS_OCR
    if not HAS_OCR:
        return None

    with _ocr_lock:
        if _ocr_instance is None:
            logger.info("Initializing OCR Engine (Warm-up)...")
            try:
                import numpy as np
                from rapidocr_onnxruntime import RapidOCR

                engine = RapidOCR(
                    intra_op_num_threads=min(4, os.cpu_count() or 1),
                    inter_op_num_threads=1,
                    det_limit_side_len=1600,
                    det_limit_type="max",
                    det_thresh=0.22,
                    det_box_thresh=0.22,
                    det_unclip_ratio=1.6,
                    text_score=0.35,
                )
                # 执行一次极小空白图预推理，触发 ONNX Runtime 内存分配与图优化，消除首次截图卡顿
                dummy = np.full((32, 32, 3), 255, dtype=np.uint8)
                engine(dummy)
                _ocr_instance = engine
                logger.info("OCR Engine initialized and warmed up successfully.")
            except ImportError:
                HAS_OCR = False
                logger.warning("OCR 库导入失败，截图功能不可用。")
                _ocr_instance = None
            except Exception as e:
                logger.error(f"Failed to initialize OCR: {e}", exc_info=True)
                _ocr_instance = None
    return _ocr_instance

def get_ocr_engine():
    """获取单例 OCR 引擎"""
    global _ocr_instance
    if _ocr_instance is None:
        init_ocr_engine()
    return _ocr_instance

def warmup_ocr_background():
    """在后台线程静默预热OCR模型"""
    if HAS_OCR:
        t = threading.Thread(target=init_ocr_engine, daemon=True)
        t.start()


_inference_lock = threading.Lock()


def _large_text_lines(image):
    """仅对平坦背景、行间留白明显的大字截图尝试原尺寸推理。"""
    import cv2
    import numpy as np

    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    background = int(gray[0, 0])
    delta = cv2.absdiff(gray, background)
    if any(edge.max() > 12 for edge in (delta[0], delta[-1], delta[:, 0], delta[:, -1])):
        return ()
    ink = delta > 40
    if ink.mean() > 0.25 or (delta <= 12).mean() < 0.75:
        return ()
    edges = np.flatnonzero(np.diff(np.r_[False, ink.any(axis=1), False]))
    bands = list(zip(edges[::2], edges[1::2]))
    if not bands or any(not 28 <= bottom - top <= 90 for top, bottom in bands):
        return ()
    return [(top + bottom) / 2 for top, bottom in bands]


def _suspect_line(item):
    box, text, *scores = item
    width = max(x for x, _ in box) - min(x for x, _ in box)
    height = max(y for _, y in box) - min(y for _, y in box)
    words = text.split()
    scattered = (len(words) >= 8 and sum(len(word) <= 2 for word in words) >= .65 * len(words)
                 and sum(len(word) == 1 for word in words) >= 4)
    return scattered or (width > 15 * height and
                         (len(text.strip()) * height < width or bool(scores and scores[0] < .65)))


def _read_long_line(gray, columns, top, bottom, background, engine):
    """Bypass detection on a missed line, cutting only at whitespace between words."""
    import cv2
    import numpy as np
    from core.ocr_regions import OCR_PADDING

    height = bottom - top
    left, right = int(columns[0]), int(columns[-1]) + 1
    gaps = np.diff(columns)
    if right - left < 15 * height or gaps.max() > 3 * height:
        return None
    spaces = np.flatnonzero(gaps >= max(4, height // 4))
    cuts = [max(0, left - 2)]
    while right - cuts[-1] > 25 * height:
        candidates = spaces[(columns[spaces] > cuts[-1] + 12 * height)
                            & (columns[spaces] < cuts[-1] + 23 * height)]
        if not candidates.size:
            return None
        index = candidates[-1]
        cuts.append(int(columns[index] + columns[index + 1]) // 2)
    cuts.append(min(gray.shape[1], right + 2))
    y1, y2 = max(0, top - 4), min(gray.shape[0], bottom + 4)
    line = gray[y1:y2]
    if background < 128:
        line = 255 - line
    crops = [cv2.cvtColor(line[:, a:b], cv2.COLOR_GRAY2BGR) for a, b in zip(cuts, cuts[1:])]
    parts, _ = engine.text_rec(crops)
    if len(parts) != len(crops) or any(not s.strip() or score < .8 for s, score in parts):
        return None
    text = " ".join(s.strip() for s, _ in parts)
    box = [[x + OCR_PADDING, y + OCR_PADDING] for x, y in
           ((left, y1), (right, y1), (right, y2), (left, y2))]
    item = (box, text, min(score for _, score in parts))
    return None if _suspect_line(item) else item


def _recover_missing_lines(image, result, engine, cancelled):
    """Check wide, flat-background text for ink bands missed by the detector."""
    import cv2
    import numpy as np
    from core.ocr_regions import OCR_PADDING

    height, width = image.shape[:2]
    if width < 800 or height < 60:
        return result
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    background = int(np.bincount(gray[::4, ::4].ravel()).argmax())
    delta = cv2.absdiff(gray, background)
    if (delta <= 12).mean() < .7:
        return result
    # Exclude solid window borders and separators from the row projection.
    ink = delta > 45
    ink[:, ink.mean(axis=0) > .65] = False
    counts = ink.sum(axis=1)
    rows = (counts >= 8) & (counts < width * .65)
    edges = np.flatnonzero(np.diff(np.r_[False, rows, False]))
    reliable = [item for item in result if not _suspect_line(item)]
    recovered = []
    attempts = 0
    for top, bottom in zip(edges[::2], edges[1::2]):
        if cancelled and cancelled():
            return []
        if not 9 <= bottom - top <= 90:
            continue
        center = (top + bottom) / 2 + OCR_PADDING
        if any(min(y for x, y in box) <= center <= max(y for x, y in box)
               for box, *_ in reliable):
            continue
        columns = np.flatnonzero(ink[top:bottom].any(axis=0))
        if columns.size < 40 or columns[-1] - columns[0] < 100:
            continue
        left, right = int(columns[0]), int(columns[-1]) + 1
        attempts += 1
        if attempts > 12:
            break
        line = _read_long_line(gray, columns, int(top), int(bottom), background, engine)
        if line:
            recovered.append(line)
            continue
        origin_y = max(0, int(top) - 3)
        strip = gray[origin_y:bottom + 3, left:right]
        strip = cv2.copyMakeBorder(strip, OCR_PADDING, OCR_PADDING, OCR_PADDING, OCR_PADDING,
                                   cv2.BORDER_CONSTANT, value=background)
        if background < 128:
            strip = 255 - strip
        for box, text, score in engine(strip)[0] or []:
            if score < .65 or not text.strip() or _suspect_line((box, text, score)):
                continue
            # The strip and the main image have identical padding.
            points = [[x + left, y + origin_y] for x, y in box]
            recovered.append((points, text, score))
    if recovered:
        logger.info("OCR 补识别 %d 个文字区域", len(recovered))
        return sorted([*reliable, *recovered], key=lambda item: min(y for _, y in item[0]))
    return reliable


def _normalize_number(match):
    return match.group().replace("o", "0").replace("O", "0")


@lru_cache(maxsize=2)
def _script_recognizer(language):
    from rapidocr_onnxruntime.ch_ppocr_rec.text_recognize import TextRecognizer
    path = RESOURCE_DIR / "assets" / "ocr" / f"{language}_PP-OCRv4_rec_mobile.onnx"
    return TextRecognizer(dict(model_path=str(path), rec_batch_num=6, rec_img_shape=[3, 48, 320],
                               intra_op_num_threads=min(4, os.cpu_count() or 1), inter_op_num_threads=1))


def _recover_scripts(image, result, cancelled):
    """Retry suspicious lines only. A single recognized Han character can score near 1.0."""
    from core.ocr_regions import OCR_PADDING
    crops, indices = [], []
    for index, (box, text, *scores) in enumerate(result):
        xs, ys = zip(*box)
        height = max(ys) - min(ys)
        width = max(xs) - min(xs)
        if height < 1 or width < 1.8 * height or width > 45 * height:
            continue
        if len(text.strip()) * height >= width * .9 and (not scores or scores[0] >= .85):
            continue
        x, y = int(min(xs)) - OCR_PADDING, int(min(ys)) - OCR_PADDING
        crop = image[max(0, y-2):int(max(ys))-OCR_PADDING+2, max(0, x-2):int(max(xs))-OCR_PADDING+2]
        if crop.size:
            crops.append(crop)
            indices.append(index)
    if not crops:
        return result
    rows = list(result)
    best = {}
    for language, script in (("japan", r"[ぁ-ヿ]"), ("korean", r"[가-힣]")):
        if cancelled and cancelled():
            return []
        try:
            candidates, _ = _script_recognizer(language)(crops)
        except Exception as exc:
            logger.warning("%s OCR 补识别不可用: %s", language, type(exc).__name__)
            continue
        for index, (text, score) in zip(indices, candidates):
            if score >= .82 and score > best.get(index, 0) and re.search(script, text):
                rows[index] = (rows[index][0], text, score)
                best[index] = score
    return rows


def recognize_screenshot(image, cancelled=None):
    result = _recognize_screenshot(image, cancelled)
    result = _recover_scripts(image, result, cancelled)
    # OCR frequently reads zeros in a thousands group as lowercase letters.
    return [(box, re.sub(r"\d(?:,\s*[0-9oO]{3})+(?!\w)", _normalize_number, text), *rest)
            for box, text, *rest in result]


def _recognize_screenshot(image, cancelled=None):
    """返回带补边的原图坐标。小字、复杂背景及低置信度结果沿用双倍识别。"""
    import cv2
    import numpy as np
    from core.ocr_regions import OCR_PADDING

    engine = get_ocr_engine()
    if engine is None:
        return []
    padded = np.pad(image, ((OCR_PADDING, OCR_PADDING), (OCR_PADDING, OCR_PADDING), (0, 0)), mode="edge")
    height, width = padded.shape[:2]
    with _inference_lock:
        if cancelled and cancelled():
            return []
        if height >= 960 or width >= 1920:
            return _recover_missing_lines(image, engine(padded)[0] or [], engine, cancelled)
        lines = _large_text_lines(image)
        original = []
        if lines:
            original = engine(padded)[0] or []
            if (original and all(len(item) > 2 and item[2] >= 0.94 for item in original)
                    and all(any(min(y for x, y in box) <= center + OCR_PADDING <= max(y for x, y in box)
                                for box, *_ in original) for center in lines)):
                return original
        if cancelled and cancelled():
            return []
        enlarged = cv2.resize(padded, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
        result = engine(enlarged)[0]
        scaled = [([[x / 2, y / 2] for x, y in box], *rest) for box, *rest in result or []]
        return _recover_missing_lines(image, scaled or original, engine, cancelled)
