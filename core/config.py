import os
import sys
import logging
from logging.handlers import RotatingFileHandler
import json
import tempfile
import threading
from pathlib import Path
from dotenv import load_dotenv
import certifi

# 设置证书
os.environ['SSL_CERT_FILE'] = certifi.where()

# --- 路径管理 ---
if getattr(sys, 'frozen', False):
    # 打包后环境
    APP_DIR = Path(sys.executable).parent
    RESOURCE_DIR = Path(sys._MEIPASS) if hasattr(sys, "_MEIPASS") else APP_DIR
else:
    # 开发环境
    APP_DIR = Path(__file__).parent.parent
    RESOURCE_DIR = APP_DIR

ICON_PATH = RESOURCE_DIR

ENV_PATH = APP_DIR / '.env'
load_dotenv(ENV_PATH)

def _user_data_dir():
    override = os.getenv("MAOBOSHOT_DATA_DIR")
    if override:
        return Path(override)
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "MaoboShot"
    if sys.platform != "win32":
        return Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config") / "MaoboShot"
    base_dir = os.getenv("APPDATA") or os.getenv("LOCALAPPDATA")
    if base_dir:
        return Path(base_dir) / "MaoboShot"
    return APP_DIR / "user_data"

# --- 工具路径 ---
_tool_dir_override = os.getenv("MAOBOSHOT_TOOL_DIR")
if _tool_dir_override:
    PIPER_DIR = Path(_tool_dir_override)
elif (APP_DIR / "piper").exists():
    PIPER_DIR = APP_DIR / "piper"
else:
    PIPER_DIR = RESOURCE_DIR / "piper"

PIPER_EXE = PIPER_DIR / ("piper.exe" if os.name == "nt" else "piper")
PIPER_MODEL = PIPER_DIR / "zh_CN-huayan-medium.onnx"

# --- 配置管理 (支持动态设置) ---
USER_DATA_DIR = _user_data_dir()
CONFIG_FILE = USER_DATA_DIR / "config.json"
TRANSLATION_LANGUAGES = {
    "auto": "自动（中英互译）",
    "zh-CN": "简体中文", "zh-TW": "繁体中文", "en": "英语",
    "ja": "日语", "ko": "韩语", "fr": "法语", "de": "德语",
    "es": "西班牙语", "pt": "葡萄牙语", "it": "意大利语",
    "ru": "俄语", "vi": "越南语", "th": "泰语", "id": "印度尼西亚语",
    "ms": "马来语", "ar": "阿拉伯语", "hi": "印地语", "tr": "土耳其语",
    "nl": "荷兰语", "pl": "波兰语",
}
DEFAULT_CONFIG = {
    "SCREENSHOT_TRANSLATOR": "google",
    "TRANSLATION_TARGET": "auto",
    "MERGE_PARAGRAPHS": False,
    "REPAIR_BACKGROUND": False,
    "LIVE_INTERVAL": 1500,
    "WINDOW_WIDTH": 0,
    "WINDOW_OPACITY": 100,
    "FONT_SIZE": 0,
    "FOLLOW_SYSTEM": False,
    "CHECK_UPDATES": True,
    "UPDATE_PUSH": False,
    "DOUBAO_API_KEY": os.getenv("DOUBAO_API_KEY", ""),
    "DOUBAO_MODEL_EP": os.getenv("DOUBAO_MODEL_EP", ""),
    "AI_BASE_URL": os.getenv("AI_BASE_URL", "https://ark.cn-beijing.volces.com/api/v3"),
    "THEME": "fluent",
    "DISPLAY_MODE": "standard",
    "MINIMAL_ENGINE": "doubao",
    "MINIMAL_SOURCE": False,
    "MINIMAL_HOVER": True,
    "MINIMAL_DISMISS": True,
    "MINIMAL_COPY": True,
    "MINIMAL_TIMEOUT": 0,
    "USE_LOCAL_TTS": True,
    "AI_TTS_PROVIDER": "edge",
    "TTS_API_FORMAT": "speech",
    "TTS_API_KEY": os.getenv("TTS_API_KEY", ""),
    "TTS_BASE_URL": os.getenv("TTS_BASE_URL", ""),
    "TTS_MODEL": os.getenv("TTS_MODEL", ""),
    "TTS_VOICE": os.getenv("TTS_VOICE", ""),
    "TTS_STYLE": os.getenv("TTS_STYLE", ""),
    "AUDIO_OUTPUT_DEVICE": "",
    "HOTKEY_SHOW": "Alt+Q",
    "HOTKEY_SNIP": "Alt+E",
    "SELECTION_MODE": "double_copy",
    "HOTKEY_SELECTION": "Ctrl+Shift+Q",
    "PET_ENABLED": True,
    "PET_ID": "lihua",
    "PET_BUBBLE_ENABLED": True,
    "PET_SCALE": 100,
    "PET_POSITION": {}
}

_config_lock = threading.Lock()
_config_cache = None
_config_cache_key = None


def _merge_config(data):
    merged = {**DEFAULT_CONFIG, **data}
    for key, choices in (("DISPLAY_MODE", ("standard", "minimal")),
                         ("MINIMAL_ENGINE", ("doubao", "google")),
                         ("MINIMAL_TIMEOUT", (0, 5, 10, 20, 30, 60))):
        if merged[key] not in choices:
            merged[key] = DEFAULT_CONFIG[key]
    merged.pop("AUDIO_PLAYER", None)  # 旧配置中的播放器选项已移除
    target = merged["TRANSLATION_TARGET"]
    if not isinstance(target, str) or target not in TRANSLATION_LANGUAGES:
        merged["TRANSLATION_TARGET"] = "auto"
    if merged["SELECTION_MODE"] not in ("double_copy", "shortcut", "off"):
        merged["SELECTION_MODE"] = "double_copy"
    if merged["SCREENSHOT_TRANSLATOR"] not in ("google", "ai", "ocr"):
        merged["SCREENSHOT_TRANSLATOR"] = "google"
    for key, low, high in (("LIVE_INTERVAL", 600, 10000), ("WINDOW_WIDTH", 440, 960),
                           ("WINDOW_OPACITY", 55, 100), ("FONT_SIZE", 12, 26)):
        value = merged[key]
        if type(value) is not int or not low <= value <= high:
            merged[key] = DEFAULT_CONFIG[key]
    if data.get("AI_TTS_PROVIDER") == "xiaomi":
        legacy_defaults = {
            "API_KEY": "",
            "BASE_URL": "https://token-plan-cn.xiaomimimo.com/v1",
            "MODEL": "mimo-v2.5-tts",
            "VOICE": "mimo_default",
            "STYLE": "",
        }
        for field, default in legacy_defaults.items():
            legacy_key = f"XIAOMI_TTS_{field}"
            merged[f"TTS_{field}"] = data.get(legacy_key, os.getenv(legacy_key, default))
        if merged["TTS_MODEL"] == "mimo-v2-tts":
            merged["TTS_MODEL"] = "mimo-v2.5-tts"
        merged["AI_TTS_PROVIDER"] = "custom"
        merged["TTS_API_FORMAT"] = "chat"
    return merged


def invalidate_config_cache():
    """清空内存中的配置缓存，下次调用 load_app_config 时重新读取磁盘。"""
    global _config_cache, _config_cache_key
    with _config_lock:
        _config_cache = None
        _config_cache_key = None


def load_app_config():
    global _config_cache, _config_cache_key
    with _config_lock:
        try:
            exists = CONFIG_FILE.exists()
        except OSError as e:
            logger.warning(f"无法访问配置文件路径，使用默认配置: {e}")
            return dict(DEFAULT_CONFIG)

        if exists:
            try:
                stat = CONFIG_FILE.stat()
                cache_key = (str(CONFIG_FILE), stat.st_mtime_ns, stat.st_size)
                if _config_cache is not None and _config_cache_key == cache_key:
                    return dict(_config_cache)
                with open(CONFIG_FILE, 'r', encoding='utf-8-sig') as f:
                    data = json.load(f)
                merged = _merge_config(data)
                _config_cache = merged
                _config_cache_key = cache_key
                return dict(merged)
            except Exception as e:
                logger.error(f"加载配置文件失败: {e}")
        else:
            cache_key = (str(CONFIG_FILE), None, None)
            if _config_cache is not None and _config_cache_key == cache_key:
                return dict(_config_cache)
            merged = dict(DEFAULT_CONFIG)
            _config_cache = merged
            _config_cache_key = cache_key
            return dict(merged)
    # 兼容环境变量作为初始回退
    return dict(DEFAULT_CONFIG)


def save_app_config(data):
    global _config_cache, _config_cache_key
    tmp_path = None
    try:
        target_dir = CONFIG_FILE.parent
        target_dir.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=f"{CONFIG_FILE.stem}.",
            suffix=".tmp",
            dir=str(target_dir),
        )
        tmp_path = Path(tmp_name)
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=4)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, CONFIG_FILE)
        with _config_lock:
            merged = _merge_config(data)
            stat = CONFIG_FILE.stat()
            _config_cache = merged
            _config_cache_key = (str(CONFIG_FILE), stat.st_mtime_ns, stat.st_size)
        return True
    except Exception as e:
        logger.error(f"保存配置文件失败: {e}")
        if tmp_path and tmp_path.exists():
            try:
                tmp_path.unlink()
            except Exception:
                pass
        return False

HYBRID_THRESHOLD = 30  # 语音合成阈值

# --- 日志配置 ---
LOG_FILE = USER_DATA_DIR / "manboshot_error.log"

def setup_logging():
    handlers = []
    try:
        if "unittest" in sys.modules or "pytest" in sys.modules:
            return
        USER_DATA_DIR.mkdir(parents=True, exist_ok=True)
        handlers.append(
            RotatingFileHandler(
                LOG_FILE,
                maxBytes=2 * 1024 * 1024,
                backupCount=2,
                encoding='utf-8',
            )
        )
    except OSError:
        # 目录只读、文件被高权限进程占用或沙盒受限时降级为控制台日志，避免导入崩溃
        pass

    if sys.stdout is not None:
        handlers.append(logging.StreamHandler(sys.stdout))

    if not handlers:
        handlers.append(logging.NullHandler())

    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
        handlers=handlers,
    )

setup_logging()
logger = logging.getLogger("ManboShot")
