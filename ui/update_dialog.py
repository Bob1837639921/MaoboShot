"""Release details, download progress and hand-off to the Windows installer."""
from concurrent.futures import Future
from pathlib import Path
import subprocess
import shutil
import os
import sys
import threading
import time

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QProgressBar,
                               QPushButton, QTextBrowser, QVBoxLayout)

from core.config import load_app_config, logger, RESOURCE_DIR
from core.updates import download, partial_path
from core.version import VERSION
from ui.corners import PANEL, ToolDialog, surface
from ui.theme import effective_theme, theme_palette


def managed_install():
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return False
    import winreg
    key = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\ManboShot.Desktop_is1"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0,
                            winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as handle:
            directory = Path(winreg.QueryValueEx(handle, "InstallLocation")[0])
        return (directory / "ManboShot.exe").samefile(sys.executable)
    except OSError:
        return False


def _fetch(update, cancel, state, future):
    def report(value):
        state.setdefault("offset", max(0, value))
        state["bytes"] = value

    try:
        path = download(update, report, cancel)
        if cancel.is_set():
            path.unlink(missing_ok=True)
            path.parent.rmdir()
            raise InterruptedError()
        future.set_result(path)
    except Exception as error:
        future.set_exception(error)


def start_installer(path, managed, digest=None):
    if managed and digest:
        guard = path.parent / "ManboUpdate.exe"
        shutil.copyfile(RESOURCE_DIR / guard.name, guard)
        subprocess.Popen([str(guard), str(path), str(Path(sys.executable).parent), str(os.getpid()), digest],
                         cwd=path.parent, close_fds=True)
        return
    args = [str(path), "/NORESTART"]
    if managed:
        args.extend(["/SILENT", "/MANBOUPDATE=1", "/LOG=" + str(path.parent / "upgrade.log")])
    subprocess.Popen(args, cwd=path.parent, close_fds=True)


class UpdateDialog(ToolDialog):
    install_started = Signal()
    later = Signal()
    skipped = Signal(str)

    def __init__(self, update):
        super().__init__(None, Qt.Dialog | Qt.WindowCloseButtonHint | Qt.WindowTitleHint)
        self.setAttribute(Qt.WA_QuitOnClose, False)
        from ui.brand import app_icon
        self.setWindowIcon(app_icon())
        self.setWindowTitle("ManboShot · 软件更新")
        self.managed = managed_install()
        if not self.managed and update.fallback:
            update = update.fallback
        self.release = update
        self.cancel = threading.Event()
        self.pending = None
        self.state = {}
        self.verifying = False
        self.poll = QTimer(self)
        self.poll.setInterval(100)
        self.poll.timeout.connect(self.tick)
        self.setMinimumWidth(470)
        self.resize(490, 438)
        palette = theme_palette(effective_theme(load_app_config()))
        self.setStyleSheet(f"""
            QLabel {{color:{palette['muted']};font-size:13px;}}
            QLabel#title {{color:{palette['text']};font-size:21px;font-weight:700;}}
            QTextBrowser {{border:1px solid transparent;background:transparent;
                color:{palette['text']};font-size:14px;padding:10px;}}
            QProgressBar {{background:{palette['border']};border:none;border-radius:4px;}}
            QProgressBar::chunk {{background:{palette['primary']};border-radius:4px;}}
            QPushButton {{padding:9px 18px; background:transparent; border:none;
                color:{palette['text']};font-size:13px;}}
            QPushButton#primary {{color:white;font-weight:600;}}
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(12)
        self.add_header(layout, palette)
        self.title = QLabel(f"发现新版本  {update.version}")
        self.title.setObjectName("title")
        layout.addWidget(self.title)
        self.details = QLabel()
        self.refresh_details()
        layout.addWidget(self.details)
        notes = QTextBrowser()
        surface(notes, palette["surface"], PANEL, palette["border"])
        import re
        body = re.sub(r"^#{1,6} +", "", update.notes.strip(), flags=re.MULTILINE)
        body = re.sub(r"^[-*] +", "• ", body, flags=re.MULTILINE)
        notes.setPlainText(body.replace("**", "").replace("`", "") or "此版本没有提供更新说明。")
        layout.addWidget(notes, 1)
        self.bar = QProgressBar()
        self.bar.setFixedHeight(8)
        self.bar.setTextVisible(False)
        self.bar.setValue(0)
        self.bar.hide()
        layout.addWidget(self.bar)
        self.status = QLabel("安装时将自动重启 ManboShot，保留当前设置。" if self.managed else
                             "当前运行的是免安装版。下载后将打开安装向导，原目录保持不变。")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        row = QHBoxLayout()
        self.skip = QPushButton("跳过此版本")
        self.skip.setCursor(Qt.PointingHandCursor)
        self.skip.setAutoDefault(False)
        self.skip.clicked.connect(self.skip_version)
        row.addWidget(self.skip)
        row.addStretch()
        self.secondary = QPushButton("稍后提醒")
        self.primary = QPushButton("立即更新" if self.managed else "下载并安装")
        if partial_path(update).is_file():
            self.primary.setText("继续下载")
        self.primary.setObjectName("primary")
        for button in (self.secondary, self.primary):
            button.setCursor(Qt.PointingHandCursor)
            button.setAutoDefault(False)
            row.addWidget(button)
        layout.addLayout(row)
        for button in (self.skip, self.secondary):
            surface(button, palette["surface"], stroke=palette["border"], hover=palette["active"])
        surface(self.primary, palette["primary"], hover=palette["primary_hover"])
        self.secondary.clicked.connect(self.defer)
        self.primary.clicked.connect(self.begin)

    def refresh_details(self):
        kind = "增量更新" if self.release.delta else "完整更新"
        self.details.setText(f"{VERSION}  →  {self.release.version}     ·     {kind}   {self.release.size/1048576:.1f} MiB")

    def skip_version(self):
        self.skipped.emit(self.release.version)
        self.reject()

    def defer(self):
        if self.pending is None:
            self.later.emit()
        self.reject()

    def reject(self):
        if self.pending is not None:
            self.cancel.set()
            self.secondary.setEnabled(False)
            self.status.setText("正在暂停，将保留已下载内容…")
            return
        super().reject()

    def begin(self):
        if self.pending is not None:
            return
        self.cancel = threading.Event()
        self.state = {"bytes": 0}
        self.samples = []
        self.verifying = False
        self.pending = Future()
        self.started = time.monotonic()
        self.title.setText("正在下载更新")
        self.skip.hide()
        self.primary.hide()
        self.secondary.setText("暂停下载")
        self.bar.setRange(0, 100)
        self.bar.setValue(0)
        self.bar.show()
        self.poll.start()
        self.tick()
        threading.Thread(target=_fetch, args=(self.release, self.cancel, self.state, self.pending),
                         name="update-download", daemon=True).start()

    def tick(self):
        received = self.state["bytes"]
        if self.pending.done() and not self.cancel.is_set() and self.pending.exception() is None and not self.verifying:
            self.verifying = True
            self.title.setText("下载完成")
            self.bar.setValue(100)
            self.status.setText("文件大小和 SHA-256 校验通过")
            return
        if not self.pending.done():
            if self.cancel.is_set():
                return
            if received < 0:
                self.status.setText("正在校验安装包…")
                self.bar.setValue(100)
                return
            percent = received * 100 // self.release.size
            now = time.monotonic()
            if "offset" not in self.state:
                self.samples = []
            if not self.samples or received < self.samples[-1][1]:
                self.samples = [(now, received)]
            if now - self.samples[-1][0] >= .5:
                self.samples.append((now, received))
            self.samples = self.samples[-30:]
            rate = (received-self.samples[0][1]) / 1048576 / max(.1, now-self.samples[0][0])
            self.bar.setValue(percent)
            speed = f"{rate:.1f} MiB/s" if rate >= 1 else f"{rate*1024:.0f} KiB/s"
            remaining = (self.release.size-received) / 1048576
            eta = ""
            if rate > 0 and time.monotonic()-self.started >= 3:
                seconds = round(remaining / rate)
                eta = f"  ·  约 {seconds//60} 分 {seconds%60} 秒" if seconds >= 60 else f"  ·  约 {seconds} 秒"
            self.status.setText(f"{percent}%   {received/1048576:.1f} / {self.release.size/1048576:.1f} MiB"
                                f"  ·  {speed}{eta}")
            return
        self.poll.stop()
        future, self.pending = self.pending, None
        self.secondary.setEnabled(True)
        if self.cancel.is_set():
            if future.exception() is None:
                future.result().unlink(missing_ok=True)
            self.reject()
            return
        try:
            path = future.result()
            self.bar.setValue(100)
            self.title.setText("校验通过，正在安装")
            self.status.setText("ManboShot 即将重新启动…" if self.managed else "正在启动安装程序…")
            self.repaint()
            start_installer(path, self.managed, self.release.digest)
        except Exception as error:
            logger.warning("软件更新失败 %s", type(error).__name__)
            if self.release.fallback and isinstance(error, ValueError):
                self.status.setText("增量校验失败，切换到完整安装包")
                self.release = self.release.fallback
                self.refresh_details()
                self.begin()
                return
            self.skip.show()
            self.title.setText("更新未完成")
            self.status.setText("安装包校验失败，已阻止安装。" if isinstance(error, ValueError)
                                else "无法下载或启动安装包。请检查网络和磁盘空间后重试。")
            self.bar.hide()
            self.primary.setText("重试")
            self.primary.show()
            self.secondary.setText("稍后提醒")
            return
        logger.info("启动版本更新 %s -> %s", VERSION, self.release.version)
        self.accept()
        self.install_started.emit()
