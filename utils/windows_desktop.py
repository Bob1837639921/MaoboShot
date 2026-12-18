import ctypes
import time

import pyperclip
from PySide6.QtCore import QTimer
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QApplication

from core.config import load_app_config, logger
from utils.win_api import (
    WM_HOTKEY, WM_CLIPBOARDUPDATE, HOTKEY_ID_SHOW, HOTKEY_ID_SNIP, parse_hotkey_string,
)


def clipboard_text():
    try:
        return pyperclip.paste()
    except Exception:
        return ""


def bind(self):
    self.hwnd = int(self.winId())

    # 先注销旧热键，以支持在运行时热重载
    try:
        ctypes.windll.user32.UnregisterHotKey(self.hwnd, HOTKEY_ID_SHOW)
        ctypes.windll.user32.UnregisterHotKey(self.hwnd, HOTKEY_ID_SNIP)
    except Exception:
        pass

    config = load_app_config()
    show_str = config.get("HOTKEY_SHOW", "Alt+Q")
    snip_str = config.get("HOTKEY_SNIP", "Alt+E")

    mod_show, vk_show = parse_hotkey_string(show_str)
    mod_snip, vk_snip = parse_hotkey_string(snip_str)

    if vk_show:
        if not ctypes.windll.user32.RegisterHotKey(self.hwnd, HOTKEY_ID_SHOW, mod_show, vk_show):
            logger.warning(f"无法注册唤醒热键 {show_str}，可能被占用！")
            if hasattr(self, "tray_icon"):
                self.tray_icon.showMessage("快捷键注册失败", f"{show_str} 可能已被占用，请到通用设置更换。")
    else:
        logger.warning(f"唤醒热键 {show_str} 解析失败！")

    if vk_snip:
        if not ctypes.windll.user32.RegisterHotKey(self.hwnd, HOTKEY_ID_SNIP, mod_snip, vk_snip):
            logger.warning(f"无法注册截图热键 {snip_str}，可能被占用！")
            if hasattr(self, "tray_icon"):
                self.tray_icon.showMessage("快捷键注册失败", f"{snip_str} 可能已被占用，请到通用设置更换。")
    else:
        logger.warning(f"截图热键 {snip_str} 解析失败！")

    if not getattr(self, '_clipboard_listener_registered', False):
        if ctypes.windll.user32.AddClipboardFormatListener(self.hwnd):
            self._clipboard_listener_registered = True
        else:
            logger.warning("无法注册剪贴板监听！")

    self.input_edit.setPlaceholderText("输入或粘贴需要翻译的内容")


def handle_event(self, eventType, message):
    try:
        if eventType == b"windows_generic_MSG":
            msg = ctypes.wintypes.MSG.from_address(int(message))

            if msg.message == WM_HOTKEY:
                if msg.wParam == HOTKEY_ID_SHOW:
                    if self.isVisible() and (self.isActiveWindow() or self.input_edit.hasFocus()):
                        self.hide()
                    else:
                        self.handle_show_window(reset=True)
                elif msg.wParam == HOTKEY_ID_SNIP:
                    self.start_snipping()

            elif msg.message == WM_CLIPBOARDUPDATE:
                # 🛡️ 守卫条件：
                # 1. 如果窗口可见，且 (处于激活状态 OR 鼠标正悬停在窗口上)，忽略！(防止内部框选触发)
                # 2. 如果正处于强制冷却期内，忽略！
                is_under_mouse = self.underMouse()
                if not is_under_mouse:
                    # 兼容多屏幕 DPI 的全局坐标检测
                    pos = QCursor.pos()
                    global_top_left = self.mapToGlobal(self.rect().topLeft())
                    global_bottom_right = self.mapToGlobal(self.rect().bottomRight())
                    if global_top_left.x() <= pos.x() <= global_bottom_right.x() and global_top_left.y() <= pos.y() <= global_bottom_right.y():
                        is_under_mouse = True

                is_active = self.isActiveWindow() or self.hasFocus() or self.input_edit.hasFocus()
                if QApplication.activeWindow() == self:
                    is_active = True

                if (self.isVisible() and (is_active or is_under_mouse)) or time.time() < self._clipboard_suppress_until:
                    pass
                else:
                    # 记录事件发生瞬间的 Ctrl 键物理状态 (0x11 = VK_CONTROL)
                    self._ctrl_pressed_during_copy = bool(ctypes.windll.user32.GetAsyncKeyState(0x11) & 0x8000)
                    QTimer.singleShot(50, self._process_clipboard)

    except Exception as e:
        logger.error(f"nativeEvent Error: {e}")


def unbind(self):
    try:
        ctypes.windll.user32.UnregisterHotKey(self.hwnd, HOTKEY_ID_SHOW)
        ctypes.windll.user32.UnregisterHotKey(self.hwnd, HOTKEY_ID_SNIP)
        ctypes.windll.user32.RemoveClipboardFormatListener(self.hwnd)
    except Exception:
        pass
