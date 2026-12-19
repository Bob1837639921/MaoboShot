import sys
import os
# NumPy 在导入时初始化 OpenBLAS。图片转换无需大型矩阵线程池。
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
from core.config import logger, load_app_config, USER_DATA_DIR
from utils.desktop import (
    acquire_single_instance_mutex,
    elevate_privileges,
    release_single_instance_mutex,
)
from core.tts_engine import cleanup_tts_processes, cleanup_stale_tts_temp_files, warmup_tts
from core.ocr_engine import warmup_ocr_background
from ui.main_window import FloatingWindow

def signal_update_ready():
    import ctypes
    from ctypes import wintypes
    name = os.environ.pop("MANBO_READY_EVENT", "")
    if not name.startswith("Local\\ManboReady-") or sys.platform != "win32":
        return
    kernel = ctypes.windll.kernel32
    kernel.OpenEventW.restype = wintypes.HANDLE
    handle = kernel.OpenEventW(2, False, name)
    if handle:
        try:
            kernel.SetEvent(wintypes.HANDLE(handle))
        finally:
            kernel.CloseHandle(wintypes.HANDLE(handle))


def main():
    # 绿色版和安装版默认使用当前用户权限。
    if "--admin" in sys.argv and "--no-admin" not in sys.argv:
        elevate_privileges()

    if not acquire_single_instance_mutex():
        logger.warning("ManboShot 已在运行，忽略重复启动。")
        return

    import faulthandler
    try:
        fault_log = (USER_DATA_DIR / "native-crash.log").open("ab")
        faulthandler.enable(file=fault_log)
    except OSError:
        logger.warning("无法启用崩溃诊断")
    logger.info("启动主进程，PID=%d", os.getpid())
    # 初始化应用
    from ui.brand import set_process_identity, app_icon
    set_process_identity()
    app = QApplication(sys.argv)
    app.setWindowIcon(app_icon())
    from core.version import VERSION
    app.setApplicationName("ManboShot")
    app.setApplicationVersion(VERSION)
    app.setQuitOnLastWindowClosed(False)

    # 实例化并初始化主窗口（托盘与热键优先瞬时就绪，随后异步预热 OCR 与清理历史残留音频）
    try:
        window = FloatingWindow()
        if "--preview-minimal" in sys.argv and window.minimal:
            # Local layout sample only. Never read the clipboard or call a provider.
            sample = "A good translation feels as though it were written in the reader’s own language."
            window.input_edit.setPlainText(sample)
            window.current_text_for_speech = sample
            window.mini.begin()
            window.update_translation({
                "doubao": "好的翻译读起来自然流畅，仿佛作者原本就用你的母语写作。",
                "google": "好的译文读起来，就像是用读者的母语写成的。",
                "target": "zh-CN",
            }, notify_pet=False)
            window.handle_show_window()
        if "--preview-pet" in sys.argv and window.pet.sprite.seated_tabby:
            window.pet.sprite.play_action("wave")
            QTimer.singleShot(2200, window.pet.preview_reading)
        if "--update-failed" in sys.argv:
            window.tray_icon.showMessage("更新未完成", "已重新启动原版本，请稍后重试。")
        if os.environ.get("MANBO_READY_EVENT"):
            QTimer.singleShot(1500, signal_update_ready)
        QTimer.singleShot(150, warmup_ocr_background)
        QTimer.singleShot(500, cleanup_stale_tts_temp_files)
        QTimer.singleShot(900, warmup_tts)
        app.aboutToQuit.connect(lambda: logger.info("应用进入退出流程，PID=%d", os.getpid()))
        app.aboutToQuit.connect(window.shutdown)
        app.aboutToQuit.connect(cleanup_tts_processes)
        app.aboutToQuit.connect(release_single_instance_mutex)
        # window 默认是隐藏的，由热键触发或托盘点击触发
        config = load_app_config()
        show_str = config.get("HOTKEY_SHOW", "Alt+Q")
        snip_str = config.get("HOTKEY_SNIP", "Alt+E")
        if sys.platform == "win32":
            selection = {"double_copy": "双按 Ctrl+C", "shortcut": config["HOTKEY_SELECTION"],
                         "off": "已关闭"}[config["SELECTION_MODE"]]
            logger.info("ManboShot 助手已启动，唤醒 %s，划词 %s，截图 %s。", show_str, selection, snip_str)
        else:
            window.handle_show_window()
            logger.info("ManboShot 已启动，使用应用菜单或窗口内快捷键操作。")
        code = app.exec()
        logger.info("应用事件循环结束，PID=%d，退出码=%d", os.getpid(), code)
        sys.exit(code)
    except Exception as e:
        logger.error(f"应用崩溃: {e}", exc_info=True)
        sys.exit(1)

if __name__ == "__main__":
    main()
