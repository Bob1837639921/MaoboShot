import importlib.util
import os
import threading
from core.config import logger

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


def recognize_screenshot(image, cancelled=None):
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
            return engine(padded)[0] or []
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
        if not result:
            return original
        return [([[x / 2, y / 2] for x, y in box], *rest) for box, *rest in result]
