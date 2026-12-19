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


HOTKEY_ID_SELECTION = 3
_MOD_NOREPEAT = 0x4000
user32 = ctypes.windll.user32


def conflict_key(active, keys):
    """Probe new combinations without unregistering any currently active keys."""
    for key in keys:
        modifiers, vk = parse_hotkey_string(key)
        if (modifiers, vk) in active.values():
            continue
        if not vk or not user32.RegisterHotKey(None, 0x4100, modifiers, vk):
            return key
        user32.UnregisterHotKey(None, 0x4100)
    return None


def bind(self):
    self.hwnd = int(self.winId())
    for identifier in getattr(self, "_registered_keys", {}):
        user32.UnregisterHotKey(self.hwnd, identifier)
    self._registered_keys = {}
    self._selection_request = None
    self.last_clipboard_time = 0
    self.last_clipboard_text = ""
    config = load_app_config()
    self._selection_mode = config["SELECTION_MODE"]
    keys = {HOTKEY_ID_SHOW: config["HOTKEY_SHOW"], HOTKEY_ID_SNIP: config["HOTKEY_SNIP"]}
    if self._selection_mode == "shortcut":
        keys[HOTKEY_ID_SELECTION] = config["HOTKEY_SELECTION"]
    self._bound_shortcuts = keys
    for identifier, key in keys.items():
        modifiers, vk = parse_hotkey_string(key)
        if vk and user32.RegisterHotKey(self.hwnd, identifier, modifiers | _MOD_NOREPEAT, vk):
            self._registered_keys[identifier] = (modifiers, vk)
        else:
            logger.warning("无法注册快捷键 %s", key)
            self.tray_icon.showMessage("快捷键注册失败", f"{key} 不可用，请在设置的快捷键页更换。")

    if self._selection_mode != "double_copy":
        if getattr(self, "_clipboard_listener_registered", False):
            user32.RemoveClipboardFormatListener(self.hwnd)
            self._clipboard_listener_registered = False
        return
    if not getattr(self, '_clipboard_listener_registered', False):
        if ctypes.windll.user32.AddClipboardFormatListener(self.hwnd):
            self._clipboard_listener_registered = True
        else:
            logger.warning("无法注册剪贴板监听！")

    self.input_edit.setPlaceholderText("输入或粘贴需要翻译的内容")


def _copy_selection(window):
    """Only consume a fresh copy from the foreground app that received the shortcut."""
    foreground = user32.GetForegroundWindow()
    if not foreground or QApplication.activeWindow() is not None:
        return
    request = object()
    window._selection_request = request
    deadline = time.monotonic() + 2
    _, key = window._registered_keys[HOTKEY_ID_SELECTION]

    def active():
        return (window._selection_request is request and time.monotonic() < deadline
                and user32.GetForegroundWindow() == foreground)

    def read_copy(sequence):
        if not active():
            return
        if user32.GetClipboardSequenceNumber() != sequence:
            # Ignore clipboard writes from unrelated apps while waiting for Ctrl+C.
            owner = user32.GetClipboardOwner()
            source_pid, owner_pid = ctypes.c_ulong(), ctypes.c_ulong()
            user32.GetWindowThreadProcessId(foreground, ctypes.byref(source_pid))
            user32.GetWindowThreadProcessId(owner, ctypes.byref(owner_pid))
            if not source_pid.value or owner_pid.value != source_pid.value:
                return
            text = clipboard_text()
            if text.strip():
                window._selection_request = None
                window.translate_selection(text)
                return
        QTimer.singleShot(30, lambda: read_copy(sequence))

    def send_copy():
        if not active():
            return
        if any(user32.GetAsyncKeyState(vk) & 0x8000 for vk in (key, 0x10, 0x11, 0x12, 0x5B, 0x5C)):
            QTimer.singleShot(25, send_copy)
            return
        sequence = user32.GetClipboardSequenceNumber()
        for vk, flags in ((0x11, 0), (0x43, 0), (0x43, 2), (0x11, 2)):
            user32.keybd_event(vk, 0, flags, 0)
        QTimer.singleShot(40, lambda: read_copy(sequence))

    send_copy()


def handle_event(self, eventType, message):
    try:
        if eventType == b"windows_generic_MSG":
            msg = ctypes.wintypes.MSG.from_address(int(message))

            if msg.message == WM_HOTKEY:
                settings = getattr(self, "_settings_dialog", None)
                if settings and settings.isActiveWindow():
                    recorder = settings.focusWidget()
                    if getattr(recorder, "recording", False):
                        recorder.finish(self._bound_shortcuts[msg.wParam])
                        return
                if msg.wParam == HOTKEY_ID_SELECTION:
                    _copy_selection(self)
                elif msg.wParam == HOTKEY_ID_SHOW:
                    if self.minimal and (not self.isVisible() or not self.mini.editing or not self.isActiveWindow()):
                        self.show_input()
                    elif self.isVisible() and (self.isActiveWindow() or self.input_edit.hasFocus()):
                        self.hide()
                    else:
                        self.handle_show_window()
                elif msg.wParam == HOTKEY_ID_SNIP:
                    self.start_snipping()

            elif msg.message == WM_CLIPBOARDUPDATE and self._selection_mode == "double_copy":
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
                    self._copy_timer.start(50)

    except Exception as e:
        logger.error(f"nativeEvent Error: {e}")


def unbind(self):
    self._selection_request = None
    try:
        ctypes.windll.user32.UnregisterHotKey(self.hwnd, HOTKEY_ID_SHOW)
        ctypes.windll.user32.UnregisterHotKey(self.hwnd, HOTKEY_ID_SNIP)
        user32.UnregisterHotKey(self.hwnd, HOTKEY_ID_SELECTION)
        ctypes.windll.user32.RemoveClipboardFormatListener(self.hwnd)
    except Exception:
        pass
