import hashlib
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from core.updates import RELEASES, download, parse_release
from package_installer import check_bundle


class ReleaseTests(TestCase):
    def setUp(self):
        from tempfile import TemporaryDirectory
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        cache = patch("core.updates.USER_DATA_DIR", Path(temp.name))
        cache.start()
        self.addCleanup(cache.stop)
        self.data = {"tag_name": "v99.0.0", "assets": [{
            "name": "ManboShot-Setup-99.0.0.exe",
            "browser_download_url": RELEASES + "/download/v99.0.0/ManboShot-Setup-99.0.0.exe",
            "size": 3, "digest": "sha256:" + hashlib.sha256(b"abc").hexdigest()}]}

    def test_setup_reuses_previous_location(self):
        script = (Path(__file__).resolve().parents[1] / "ManboShot.iss").read_text(encoding="utf-8-sig")
        for option in ("AppId=ManboShot.Desktop", "PrivilegesRequired=lowest", "UsePreviousAppDir=yes",
                       "DisableDirPage=no", "AlwaysShowDirOnReadyPage=yes"):
            self.assertIn(option, script.splitlines())

    def test_no_downgrade_or_preview(self):
        self.assertIsNone(parse_release({"tag_name":"v1.2.0"}))
        self.assertIsNone(parse_release(dict(self.data, prerelease=True)))

    def test_reject_wrong_repo_and_missing_digest(self):
        for key in ("digest", "browser_download_url"):
            with self.subTest(key=key):
                asset = dict(self.data["assets"][0], **{key:""})
                with self.assertRaises(ValueError):
                    parse_release(dict(self.data, assets=[asset]))

    @patch("core.updates.requests.get")
    def test_download_only_accepts_matching_size_and_hash(self, get):
        update = parse_release(self.data)
        response = get.return_value.__enter__.return_value
        response.url = update.url
        for content in (b"bad", b"ab", b"abcdef"):
            response.iter_content.return_value = [content]
            with self.assertRaises((ValueError, ConnectionError)):
                download(update)
        response.iter_content.return_value = [b"a", b"bc"]
        result = download(update)
        try:
            self.assertEqual(result.read_bytes(), b"abc")
        finally:
            result.unlink()
            result.parent.rmdir()

    def test_bundle_rejects_local_secrets(self):
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "_internal").mkdir()
            (root / "_internal/icon.ico").touch()
            (root / "ManboShot.exe").touch()
            check_bundle(root)
            (root / "_internal/.env").touch()
            with self.assertRaises(ValueError):
                check_bundle(root)

    def test_cancelled_transfer_does_not_launch(self):
        from threading import Event
        cancelled = Event()
        cancelled.set()
        with patch("core.updates.requests.get") as get, self.assertRaises(InterruptedError):
            download(parse_release(self.data), cancel=cancelled)
        get.assert_not_called()

    @patch("ui.update_dialog.start_installer")
    @patch("ui.update_dialog.managed_install", return_value=True)
    def test_progress_and_only_verified_handoff(self, _, start):
        from PySide6.QtWidgets import QApplication
        from ui.update_dialog import UpdateDialog
        app = QApplication.instance() or QApplication([])
        dialog = UpdateDialog(parse_release(self.data))
        dialog.show()
        self.addCleanup(dialog.close)
        signals = []
        dialog.install_started.connect(lambda: signals.append(True))
        with patch("ui.update_dialog.threading.Thread"):
            dialog.primary.click()
            dialog.state["bytes"] = 2
            dialog.tick()
            self.assertEqual(dialog.bar.value(), 66)
            dialog.pending.set_exception(ValueError("corrupt"))
            dialog.tick()
            self.assertIn("校验失败", dialog.status.text())
            start.assert_not_called()
            self.assertFalse(signals)
            dialog.primary.click()
            dialog.pending.set_result(Path("test-setup.exe"))
            dialog.tick()
            dialog.tick()
            start.assert_called_once_with(Path("test-setup.exe"), True, dialog.release.digest)
            self.assertEqual(signals, [True])

    @patch("ui.update_dialog.subprocess.Popen")
    def test_install_uses_progress_and_restart_only_for_managed_app(self, popen):
        from ui.update_dialog import start_installer
        path = Path("test.exe")
        start_installer(path, True)
        args = popen.call_args.args[0]
        self.assertIn("/SILENT", args)
        self.assertIn("/MANBOUPDATE=1", args)
        self.assertIn("/NORESTART", args)
        start_installer(path, False)
        self.assertNotIn("/SILENT", popen.call_args.args[0])

    def test_notify_only_once_and_open_on_click(self):
        from PySide6.QtWidgets import QApplication
        from PySide6.QtWidgets import QWidget
        from ui.tray_icon import ManboShotTrayIcon
        from unittest.mock import Mock

        class SilentTray(ManboShotTrayIcon):
            def setup_menu(self):
                self.update_action = Mock()

            def show(self):
                pass

        app = QApplication.instance() or QApplication([])
        window = QWidget()
        with patch("ui.tray_icon.load_app_config", return_value={"CHECK_UPDATES":True}):
            tray = SilentTray(window)
            release = parse_release(self.data)
            with patch.object(tray, "showMessage") as notify:
                tray.report_update(True, release, "")
                tray.report_update(True, release, "")
                notify.assert_called_once()
                tray.messageClicked.emit()
                self.assertTrue(tray.update_dialog.isVisible())
                tray.update_dialog.secondary.click()
                self.assertFalse(tray.update_dialog.isVisible())
                self.assertEqual(tray.notified, "")
                tray.update_timer.stop()

    @patch("core.updates.requests.get")
    def test_resume_after_interruption(self, get):
        import requests
        from core.updates import partial_path
        update = parse_release(self.data)
        response = get.return_value.__enter__.return_value
        response.url = update.url
        response.status_code = 200

        def failed():
            yield b"ab"
            raise requests.ConnectionError()

        response.iter_content.return_value = failed()
        with self.assertRaises(requests.ConnectionError):
            download(update)
        self.assertEqual(partial_path(update).read_bytes(), b"ab")
        response.status_code = 206
        response.headers = {"Content-Range":"bytes 2-2/3"}
        response.iter_content.return_value = [b"c"]
        self.assertEqual(download(update).read_bytes(), b"abc")
        self.assertEqual(get.call_args.kwargs["headers"]["Range"], "bytes=2-")

    @patch("core.updates.requests.get")
    def test_server_ignores_range_or_sends_wrong_range(self, get):
        from core.updates import partial_path
        update = parse_release(self.data)
        partial = partial_path(update)
        partial.parent.mkdir()
        partial.write_bytes(b"a")
        response = get.return_value.__enter__.return_value
        response.url = update.url
        response.status_code = 206
        response.headers = {"Content-Range":"bytes 0-2/3"}
        with self.assertRaises(ValueError):
            download(update)
        partial.write_bytes(b"a")
        response.status_code = 200
        response.iter_content.return_value = [b"abc"]
        self.assertEqual(download(update).read_bytes(), b"abc")

    def test_signature_and_delta_preconditions(self):
        import json
        from tempfile import TemporaryDirectory
        from nacl.signing import SigningKey
        from core.updates import select_signed, VERSION, REPOSITORY
        signer = SigningKey.generate()
        pin = bytes(signer.verify_key)
        full = parse_release(self.data)
        name = f"ManboShot-Delta-{VERSION}-99.0.0.exe"
        self.data["assets"].append(dict(name=name,size=1,digest="sha256:"+"a"*64,
            browser_download_url=f"{RELEASES}/download/v99.0.0/{name}"))
        manifest = dict(version="99.0.0",repository=REPOSITORY,
            artifacts={name:"a"*64, self.data["assets"][0]["name"]:full.digest},
            delta={"from":VERSION,"base":{"file":full.digest}})
        raw = signer.sign(json.dumps(manifest).encode())
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "file").write_bytes(b"abc")
            selected = select_signed(self.data,full,raw,root,pin)
            self.assertTrue(selected.delta)
            self.assertEqual(selected.fallback, full)
            (root / "file").write_bytes(b"wrong")
            self.assertEqual(select_signed(self.data,full,raw,root,pin), full)
            for bad in (raw[:-1], SigningKey.generate().sign(raw.message)):
                with self.assertRaises(ValueError):
                    select_signed(self.data,full,bad,root,pin)

    def test_skip_is_persistent_and_version_specific(self):
        from tempfile import TemporaryDirectory
        from core.release_push import remember_skip, is_skipped
        with TemporaryDirectory() as tmp:
            remember_skip(Path(tmp), "1.4.1")
            self.assertTrue(is_skipped(Path(tmp), "1.4.1"))
            self.assertFalse(is_skipped(Path(tmp), "1.4.2"))

    @patch("core.release_push.requests.get")
    def test_push_only_triggers_rate_limited_recheck(self, get):
        from threading import Event
        from unittest.mock import Mock
        from core.release_push import listen
        stop, notify = Event(), Mock()
        def events():
            yield b'{"event":"message","message":"http://example.org/installer"}'
            yield b'{"event":"message","message":"v99.0.0"}'
            yield b'{"event":"message","message":"v99.0.1"}'
            stop.set()
        get.return_value.__enter__.return_value.iter_lines.return_value = events()
        listen(stop, notify)
        notify.assert_called_once_with()

    @patch("core.updates.requests.get")
    @patch("core.updates.requests.Session")
    def test_parallel_resume_and_fallback(self, session, get):
        from core.updates import Update, partial_path
        from unittest.mock import MagicMock
        data = b"abcdefgh"*1100000
        update = Update("99.0.0","https://github.com/test",hashlib.sha256(data).hexdigest(),len(data))
        partial = partial_path(update)
        partial.parent.mkdir(parents=True)
        partial.write_bytes(data[:117])
        ranges = []

        def response(url, headers, **kwargs):
            reply = MagicMock()
            reply.__enter__.return_value = reply
            reply.url = url
            start,end = map(int,headers["Range"][6:].split("-"))
            ranges.append((start,end))
            reply.status_code = 206
            reply.headers = {"Content-Range":f"bytes {start}-{end}/{len(data)}"}
            if start == 117:
                reply.iter_content.return_value = [data[start:start+32000]]
            else:
                reply.iter_content.return_value = [data[start:end+1]]
            return reply

        session.return_value.get = get
        get.side_effect = response
        progress = []
        self.assertEqual(download(update, progress.append).read_bytes(), data)
        self.assertEqual(len(ranges),6)
        self.assertIn((32117, 117+2*1024*1024-1), ranges)
        self.assertEqual(min(ranges)[0],117)
        self.assertEqual(progress[-2:], [len(data), -1])
        self.assertEqual(progress[:-1], sorted(progress[:-1]))
        get.side_effect = None
        reply = get.return_value.__enter__.return_value
        reply.status_code = 200
        reply.url = update.url
        reply.iter_content.return_value = [data]
        self.assertEqual(download(update).read_bytes(),data)

    def test_standalone_update_window_has_product_icon(self):
        from PySide6.QtWidgets import QApplication
        from ui.update_dialog import UpdateDialog
        from ui.brand import app_icon
        app = QApplication.instance() or QApplication([])
        dialog = UpdateDialog(parse_release(self.data))
        self.assertFalse(dialog.windowIcon().isNull())
        self.assertEqual(dialog.windowIcon().pixmap(32).toImage(), app_icon().pixmap(32).toImage())
        dialog.close()
