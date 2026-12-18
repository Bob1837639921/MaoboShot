import sys
import os
# NumPy 在导入时初始化 OpenBLAS。图片转换无需大型矩阵线程池。
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
from core.config import logger, load_app_config
from utils.desktop import (
    acquire_single_instance_mutex,
    elevate_privileges,
    release_single_instance_mutex,
)
from core.tts_engine import cleanup_tts_processes, cleanup_stale_tts_temp_files
from core.ocr_engine import warmup_ocr_background
from ui.main_window import FloatingWindow

def main():
    # 如果是开发环境 (非打包状态) 且没有指定 --admin 参数，或者指定了 --no-admin，则不强制提权，方便开发调试与终端日志输出
    if "--no-admin" not in sys.argv:
        if getattr(sys, 'frozen', False) or "--admin" in sys.argv:
            elevate_privileges()

    if not acquire_single_instance_mutex():
        logger.warning("ManboShot 已在运行，忽略重复启动。")
        return

    # 初始化应用
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    # 实例化并初始化主窗口（托盘与热键优先瞬时就绪，随后异步预热 OCR 与清理历史残留音频）
    try:
        window = FloatingWindow()
        QTimer.singleShot(150, warmup_ocr_background)
        QTimer.singleShot(500, cleanup_stale_tts_temp_files)
        app.aboutToQuit.connect(window.shutdown)
        app.aboutToQuit.connect(cleanup_tts_processes)
        app.aboutToQuit.connect(release_single_instance_mutex)
        # window 默认是隐藏的，由热键触发或托盘点击触发
        config = load_app_config()
        show_str = config.get("HOTKEY_SHOW", "Alt+Q")
        snip_str = config.get("HOTKEY_SNIP", "Alt+E")
        if sys.platform == "win32":
            logger.info(f"ManboShot 助手已启动，隐藏在系统托盘。使用 {show_str} 唤醒，双击 Ctrl+C 划词，{snip_str} 截图。")
        else:
            window.handle_show_window(reset=True)
            logger.info("ManboShot 已启动，使用应用菜单或窗口内快捷键操作。")
        sys.exit(app.exec())
    except Exception as e:
        logger.error(f"应用崩溃: {e}", exc_info=True)
        sys.exit(1)

if __name__ == "__main__":
    main()
