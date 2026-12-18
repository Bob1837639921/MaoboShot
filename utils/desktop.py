"""平台入口。非 Windows 环境只使用 Qt，不导入 Win32 DLL。"""
import sys

from PySide6.QtCore import Qt

WINDOWS = sys.platform == "win32"
WINDOW_TYPE = Qt.Tool if WINDOWS else Qt.Window

if WINDOWS:
    from utils.windows_desktop import bind, unbind, handle_event, clipboard_text
    from utils.win_api import (
        acquire_single_instance_mutex, release_single_instance_mutex, elevate_privileges,
        force_focus_window, monitor_pixel_bounds, SnippingMouseHook,
        WM_LBUTTONDOWN, WM_LBUTTONUP, WM_MOUSEMOVE, WM_RBUTTONUP,
    )

    def focus(window):
        force_focus_window(int(window.winId()))
else:
    from PySide6.QtCore import QLockFile
    from PySide6.QtGui import QShortcut, QKeySequence
    from PySide6.QtWidgets import QApplication
    from core.config import USER_DATA_DIR, load_app_config

    _lock = None
    # 原生指针信号仅由 Windows 的鼠标钩子发送。
    monitor_pixel_bounds = SnippingMouseHook = None
    WM_LBUTTONDOWN = WM_LBUTTONUP = WM_MOUSEMOVE = WM_RBUTTONUP = None

    def acquire_single_instance_mutex():
        global _lock
        USER_DATA_DIR.mkdir(parents=True, exist_ok=True)
        _lock = QLockFile(str(USER_DATA_DIR / "instance.lock"))
        _lock.setStaleLockTime(0)
        return _lock.tryLock(0)

    def release_single_instance_mutex():
        if _lock and _lock.isLocked():
            _lock.unlock()

    def elevate_privileges():
        pass

    def focus(window):
        window.raise_()
        window.activateWindow()

    def clipboard_text():
        return QApplication.clipboard().text()

    def handle_event(window, event_type, message):
        pass

    def unbind(window):
        for shortcut in getattr(window, "_shortcuts", []):
            shortcut.setEnabled(False)
            shortcut.deleteLater()
        window._shortcuts = []

    def bind(window):
        unbind(window)
        config = load_app_config()
        for key, action in (("HOTKEY_SHOW", window.handle_show_window),
                            ("HOTKEY_SNIP", window.start_snipping)):
            sequence = QKeySequence(config.get(key, ""))
            if not sequence.isEmpty():
                shortcut = QShortcut(sequence, window)
                shortcut.setContext(Qt.ApplicationShortcut)
                shortcut.activated.connect(action)
                window._shortcuts.append(shortcut)
        window.input_edit.setPlaceholderText("输入或粘贴需要翻译的内容")
