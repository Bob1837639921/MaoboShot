"""Windows release discovery and verified download. No installation on startup."""
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import re
import tempfile
import json
import sys
import time
import threading
from concurrent.futures import ThreadPoolExecutor
from core.config import USER_DATA_DIR
from core.release_key import PUBLIC_KEY

import requests

from core.version import REPOSITORY, VERSION

RELEASES = f"https://github.com/{REPOSITORY}/releases"
API = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
MAX_SIZE = 512 * 1024 * 1024


@dataclass(frozen=True)
class Update:
    version: str
    url: str
    digest: str
    size: int
    notes: str = ""
    delta: bool = False
    fallback: object = None
    base: object = None


def parse_release(data):
    tag = data["tag_name"]
    if data.get("draft") or data.get("prerelease"):
        return None
    if not re.fullmatch(r"v\d+\.\d+\.\d+", tag):
        raise ValueError("unknown version format")
    version = tag[1:]
    if tuple(map(int, version.split("."))) <= tuple(map(int, VERSION.split("."))):
        return None
    name = f"ManboShot-Setup-{version}.exe"
    url = f"{RELEASES}/download/{tag}/{name}"
    for asset in data["assets"]:
        digest = asset.get("digest") or ""
        if (asset.get("name") == name and asset.get("browser_download_url") == url
                and re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
                and 0 < asset["size"] <= MAX_SIZE):
            return Update(version, url, digest[7:], asset["size"], (data.get("body") or "")[:6000])
    raise ValueError("no verified installer")


def verify_manifest(raw, public_key=PUBLIC_KEY):
    from nacl.signing import VerifyKey
    from nacl.exceptions import BadSignatureError
    try:
        return json.loads(VerifyKey(public_key).verify(raw))
    except BadSignatureError as exc:
        raise ValueError("Release signature invalid") from exc


def file_sha(path):
    checksum = sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(block)
    return checksum.hexdigest()


def matches_base(root, base):
    if not base:
        return False
    try:
        for name, digest in base.items():
            path = (root / name).resolve()
            if not path.is_relative_to(root.resolve()) or file_sha(path) != digest:
                return False
        return True
    except OSError:
        return False


def select_signed(data, full, raw, installed=None, public_key=PUBLIC_KEY):
    manifest = verify_manifest(raw, public_key)
    if manifest["version"] != full.version or manifest["repository"] != REPOSITORY:
        raise ValueError("Wrong release identity")
    artifacts = manifest["artifacts"]
    if artifacts[full.url.split("/")[-1]] != full.digest:
        raise ValueError("Installer does not match signed manifest")
    delta = manifest.get("delta")
    if installed is None or not delta or delta["from"] != VERSION:
        return full
    name = f"ManboShot-Delta-{VERSION}-{full.version}.exe"
    url = f"{RELEASES}/download/v{full.version}/{name}"
    for asset in data["assets"]:
        if (asset.get("name") == name and asset.get("browser_download_url") == url
                and 0 < asset["size"] < full.size and name in artifacts
                and asset.get("digest") == "sha256:" + artifacts[name]
                and matches_base(installed, delta["base"])):
            return Update(full.version, url, artifacts[name], asset["size"], full.notes, True, full, delta["base"])
    return full


def check_release():
    response = requests.get(API, timeout=(5, 12), headers={"Accept": "application/vnd.github+json"})
    response.raise_for_status()
    data = response.json()
    full = parse_release(data)
    if not full:
        return None
    name = f"ManboShot-{full.version}.signed"
    url = f"{RELEASES}/download/v{full.version}/{name}"
    if not any(a.get("name") == name and a.get("browser_download_url") == url
               and 64 < a["size"] <= 1048576 for a in data["assets"]):
        raise ValueError("Missing signed release")
    with requests.get(url, stream=True, timeout=(6, 15)) as manifest:
        manifest.raise_for_status()
        raw = manifest.raw.read(1048577, decode_content=True)
    if len(raw) > 1048576:
        raise ValueError("Oversized release manifest")
    installed = Path(sys.executable).parent if getattr(sys, "frozen", False) else None
    return select_signed(data, full, raw, installed)


def partial_path(update):
    if not re.fullmatch("[0-9a-f]{64}", update.digest):
        raise ValueError("Invalid asset ID")
    return USER_DATA_DIR / "updates" / (update.digest + ".part")


def _range_download(update, partial, offset, progress, check_cancelled):
    """Keep at most four 2 MiB segments in memory. Commit contiguous bytes only."""
    block = 2 * 1024 * 1024
    received = {}
    initial = offset
    lock = threading.Lock()
    stop = threading.Event()
    local = threading.local()
    sessions = []

    def fetch(start):
        if not hasattr(local, "session"):
            local.session = requests.Session()
            local.url = update.url
            with lock:
                sessions.append(local.session)
        end = min(update.size, start + block) - 1
        data = bytearray()
        for attempt in range(3):
            check_cancelled()
            if stop.is_set():
                return None
            position = start + len(data)
            if position == end + 1:
                return data
            headers = {"Range": f"bytes={position}-{end}", "Accept-Encoding": "identity"}
            try:
                with local.session.get(local.url, headers=headers, stream=True, timeout=(8, 20)) as response:
                    if not response.url.startswith("https://"):
                        raise ValueError("insecure redirect")
                    if response.status_code in (200, 416):
                        return None
                    response.raise_for_status()
                    if (response.status_code != 206 or response.headers.get("Content-Range")
                            != f"bytes {position}-{end}/{update.size}"):
                        return None
                    local.url = response.url
                    for chunk in response.iter_content(65536):
                        check_cancelled()
                        if stop.is_set():
                            return None
                        if len(data) + len(chunk) > end - start + 1:
                            return None
                        data.extend(chunk)
                        if progress:
                            with lock:
                                received[start] = len(data)
                                progress(initial + sum(received.values()))
                    if len(data) == end - start + 1:
                        return data
                    raise requests.ConnectionError("incomplete range")
            except requests.RequestException:
                local.url = update.url
                if attempt == 2:
                    return None
                time.sleep(.4 * (attempt + 1))

    if progress:
        progress(offset)
    try:
        with ThreadPoolExecutor(max_workers=4, thread_name_prefix="update-range") as workers:
            pending = [workers.submit(fetch, start) for start in range(offset, min(update.size, offset+4*block), block)]
            next_start = offset + 4 * block
            with partial.open("ab") as out:
                while pending:
                    check_cancelled()
                    data = pending.pop(0).result()
                    if data is None:
                        stop.set()
                        break
                    out.write(data)
                    offset += len(data)
                    if next_start < update.size:
                        pending.append(workers.submit(fetch, next_start))
                        next_start += block
    finally:
        for session in sessions:
            session.close()
    return offset


def download(update, progress=None, cancel=None):
    def check_cancelled():
        if cancel is not None and cancel.is_set():
            raise InterruptedError("download cancelled")

    check_cancelled()
    if update.delta and not matches_base(Path(sys.executable).parent, update.base):
        raise ValueError("Installed files changed")
    partial = partial_path(update)
    partial.parent.mkdir(parents=True, exist_ok=True)
    if partial.is_symlink():
        raise ValueError("Unexpected download path")
    offset = partial.stat().st_size if partial.exists() else 0
    if offset > update.size:
        partial.unlink()
        offset = 0
    if update.size - offset >= 8 * 1024 * 1024:
        offset = _range_download(update, partial, offset, progress, check_cancelled)
        check_cancelled()
    if offset < update.size:
        headers = {"Accept-Encoding": "identity"}
        if offset:
            headers["Range"] = f"bytes={offset}-"
        with requests.get(update.url, headers=headers, stream=True, timeout=(8, 30)) as response:
            if response.status_code == 416 and offset:
                partial.unlink(missing_ok=True)
                return download(update, progress, cancel)
            response.raise_for_status()
            if not response.url.startswith("https://"):
                raise ValueError("insecure redirect")
            if response.status_code == 206:
                expected = f"bytes {offset}-{update.size-1}/{update.size}"
                if response.headers.get("Content-Range") != expected:
                    partial.unlink(missing_ok=True)
                    raise ValueError("unexpected range")
            else:
                offset = 0
            if progress:
                progress(offset)
            with partial.open("ab" if offset else "wb") as out:
                for chunk in response.iter_content(256 * 1024):
                    check_cancelled()
                    if offset + len(chunk) > update.size:
                        out.seek(0)
                        out.truncate()
                        raise ValueError("unexpected length")
                    out.write(chunk)
                    offset += len(chunk)
                    if progress:
                        progress(offset)
    check_cancelled()
    if progress:
        progress(-1)
    if offset != update.size:
        raise ConnectionError("short download")
    if file_sha(partial) != update.digest:
        partial.unlink(missing_ok=True)
        raise ValueError("installer checksum mismatch")
    check_cancelled()
    folder = Path(tempfile.mkdtemp(prefix="ManboShot-", dir=partial.parent))
    target = folder / f"ManboShot-Setup-{update.version}.exe"
    partial.replace(target)
    return target
