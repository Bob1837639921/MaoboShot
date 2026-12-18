"""Shared identity for the Windows taskbar and standalone Qt windows."""
import sys

from PySide6.QtGui import QIcon
from core.config import ICON_PATH, logger


def app_icon():
    return QIcon(str(ICON_PATH / "icon.ico"))


def set_process_identity():
    if sys.platform == "win32":
        import ctypes
        result = ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ManboShot.Desktop")
        if result != 0:
            logger.warning("Windows application identity unavailable: %s", result)
