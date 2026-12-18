import sys
from pathlib import Path

RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"


def startup_enabled():
    if sys.platform != "win32":
        return None
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN) as key:
            return bool(winreg.QueryValueEx(key, "ManboShot")[0])
    except FileNotFoundError:
        return False
    except OSError:
        return None


def set_startup(enabled):
    import winreg
    from subprocess import list2cmdline
    args = [sys.executable]
    if not getattr(sys, "frozen", False):
        args.append(str(Path(__file__).resolve().parents[1] / "main.py"))
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN) as key:
        if enabled:
            winreg.SetValueEx(key, "ManboShot", 0, winreg.REG_SZ, list2cmdline(args + ["--no-admin"]))
        elif startup_enabled():
            winreg.DeleteValue(key, "ManboShot")
