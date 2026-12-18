import ctypes
from ctypes import wintypes
import sys

# --- 🛡️ Windows API 常量 (商业级稳定快捷键) ---
WM_HOTKEY = 0x0312
WM_CLIPBOARDUPDATE = 0x031D
WM_POWERBROADCAST = 0x0218
PBT_APMRESUMEAUTOMATIC = 0x0012
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONUP = 0x0205

MOD_ALT = 0x0001
VK_Q = 0x51
VK_E = 0x45

HOTKEY_ID_SHOW = 1
HOTKEY_ID_SNIP = 2

ERROR_ALREADY_EXISTS = 183
SINGLE_INSTANCE_MUTEX_NAME = "Local\\ManboShot_SingleInstance_Mutex"

# 🛠️ Windows 底层工具箱
user32 = ctypes.windll.user32 if sys.platform == "win32" else None
kernel32 = ctypes.windll.kernel32 if sys.platform == "win32" else None
_instance_mutex_handle = None


class MonitorInfo(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.DWORD),
        ("monitor", wintypes.RECT),
        ("work_area", wintypes.RECT),
        ("flags", wintypes.DWORD),
    ]


def monitor_pixel_bounds(hwnd):
    """Return the native pixel bounds of the monitor containing the window."""
    monitor_from_window = user32.MonitorFromWindow
    monitor_from_window.argtypes = (wintypes.HWND, wintypes.DWORD)
    monitor_from_window.restype = wintypes.HMONITOR
    get_monitor_info = user32.GetMonitorInfoW
    get_monitor_info.argtypes = (wintypes.HMONITOR, ctypes.POINTER(MonitorInfo))
    get_monitor_info.restype = wintypes.BOOL

    monitor_default_to_nearest = 2
    monitor = monitor_from_window(hwnd, monitor_default_to_nearest)
    info = MonitorInfo()
    info.size = ctypes.sizeof(info)
    if not monitor or not get_monitor_info(monitor, ctypes.byref(info)):
        raise OSError("Could not get monitor pixel bounds")
    rect = info.monitor
    return rect.left, rect.top, rect.right, rect.bottom


class SnippingMouseHook:
    """Route pointer input on the selected monitor while the overlay is open."""

    def __init__(self, bounds, post_event):
        left, top, right, bottom = bounds
        self.dragging = False
        result_type = ctypes.c_ssize_t
        hook_proc = ctypes.WINFUNCTYPE(result_type, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
        set_hook = user32.SetWindowsHookExW
        set_hook.argtypes = (ctypes.c_int, hook_proc, wintypes.HINSTANCE, wintypes.DWORD)
        set_hook.restype = wintypes.HHOOK
        next_hook = user32.CallNextHookEx
        next_hook.argtypes = (wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
        next_hook.restype = result_type
        self._unhook = user32.UnhookWindowsHookEx
        self._unhook.argtypes = (wintypes.HHOOK,)
        self._unhook.restype = wintypes.BOOL

        @hook_proc
        def dispatch(code, message, data):
            if code == 0:
                # MSLLHOOKSTRUCT starts with the physical cursor coordinates.
                point = wintypes.POINT.from_address(data)
                inside = left <= point.x < right and top <= point.y < bottom
                if message == WM_LBUTTONDOWN and inside:
                    self.dragging = True
                    post_event(message, point.x, point.y)
                    return 1
                if self.dragging and message in (WM_MOUSEMOVE, WM_LBUTTONUP):
                    self.dragging = message != WM_LBUTTONUP
                    post_event(message, min(max(point.x, left), right - 1), min(max(point.y, top), bottom - 1))
                    if message == WM_LBUTTONUP:
                        return 1
                if inside and message in (WM_RBUTTONDOWN, WM_RBUTTONUP):
                    if message == WM_RBUTTONUP:
                        post_event(message, point.x, point.y)
                    return 1
            return next_hook(None, code, message, data)

        self._callback = dispatch
        self._handle = set_hook(14, self._callback, None, 0)  # WH_MOUSE_LL
        if not self._handle:
            raise OSError("Could not install the screenshot mouse hook")

    def close(self):
        if self._handle and self._unhook(self._handle):
            self._handle = None


def acquire_single_instance_mutex(mutex_name: str = SINGLE_INSTANCE_MUTEX_NAME) -> bool:
    """获取单实例互斥体；若已有实例运行则返回 False。"""
    global _instance_mutex_handle
    handle = kernel32.CreateMutexW(None, False, mutex_name)
    if not handle:
        return True
    if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return False
    _instance_mutex_handle = handle
    return True


def release_single_instance_mutex():
    """释放当前进程持有的单实例互斥体。"""
    global _instance_mutex_handle
    if _instance_mutex_handle:
        kernel32.CloseHandle(_instance_mutex_handle)
        _instance_mutex_handle = None


def is_admin():
    """检测当前进程是否拥有管理员权限"""
    try:
        return ctypes.windll.shell32.IsUserAnAdmin()
    except Exception:
        return False

def force_focus_window(hwnd):
    """强制获取窗口焦点"""
    if not hwnd: return
    h_foreground = user32.GetForegroundWindow()
    u_foreground_thread = user32.GetWindowThreadProcessId(h_foreground, None)
    u_current_thread = kernel32.GetCurrentThreadId()
    
    if u_foreground_thread != u_current_thread:
        try:
            user32.AttachThreadInput(u_foreground_thread, u_current_thread, True)
            user32.ShowWindow(hwnd, 9) 
            user32.SetForegroundWindow(hwnd)
            user32.SetFocus(hwnd)
        finally:
            user32.AttachThreadInput(u_foreground_thread, u_current_thread, False)
    else:
        user32.ShowWindow(hwnd, 9)
        user32.SetForegroundWindow(hwnd)
        user32.SetFocus(hwnd)

def elevate_privileges():
    """请求提升管理员权限"""
    if not is_admin():
        ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, " ".join(sys.argv), None, 1)
        sys.exit()

VK_MAP = {
    # 字母 A-Z
    **{chr(i): i for i in range(0x41, 0x5B)},
    # 数字 0-9
    **{str(i): i + 0x30 for i in range(10)},
    # 功能键 F1-F12
    **{f"F{i}": 0x70 + i - 1 for i in range(1, 13)},
}

MOD_MAP = {
    "Alt": 0x0001,
    "Ctrl": 0x0002,
    "Control": 0x0002,
    "Shift": 0x0004,
    "Win": 0x0008,
}

def parse_hotkey_string(hotkey_str: str) -> tuple[int, int]:
    """
    将 "Alt+Q", "Ctrl+Alt+S" 等快捷键字符串解析为 Windows RegisterHotKey 所需的 (modifiers, vk)
    若解析失败返回 (0, 0)
    """
    if not hotkey_str:
        return 0, 0
    
    parts = [p.strip() for p in hotkey_str.split('+') if p.strip()]
    modifiers = 0
    vk = 0
    
    for part in parts:
        part_cap = part.capitalize()
        if part_cap in MOD_MAP:
            modifiers |= MOD_MAP[part_cap]
        else:
            part_upper = part.upper()
            if part_upper in VK_MAP:
                vk = VK_MAP[part_upper]
            elif len(part) == 1:
                vk = ord(part_upper)
                
    return modifiers, vk
