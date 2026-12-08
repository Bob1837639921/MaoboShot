import importlib.util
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
