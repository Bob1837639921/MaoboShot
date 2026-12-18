"""Record the commit used for a local build."""
import os
from pathlib import Path
import subprocess
import sys




def git(*args):
    return subprocess.check_output(
        ["git", *args], timeout=15, stderr=subprocess.DEVNULL,
        cwd=Path(__file__).resolve().parents[1],
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
    ).decode("utf-8", errors="replace").strip()


def base_revision():
    if getattr(sys, "frozen", False):
        return (Path(sys._MEIPASS) / "revision.txt").read_text(encoding="ascii").strip()
    return git("rev-parse", "HEAD") + ("+local" if git("status", "--porcelain") else "")
