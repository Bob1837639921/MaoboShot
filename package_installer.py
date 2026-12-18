"""Build Windows setup, portable archive and checksums from one clean bundle."""
import argparse
import hashlib
import json
import re
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZIP_DEFLATED

from core.version import VERSION, REPOSITORY
from core.updates import file_sha
from release_signing import signing_key

ROOT = Path(__file__).resolve().parent


def compiler():
    candidates = [os.getenv("ISCC"), shutil.which("ISCC"), ROOT / "tmp/Inno7/ISCC.exe"]
    for base in ("LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)"):
        if os.getenv(base):
            folder = Path(os.environ[base])
            if base == "LOCALAPPDATA":
                folder /= "Programs"
            candidates.append(folder / "Inno Setup 7/ISCC.exe")
    for path in candidates:
        if path and Path(path).is_file():
            return str(Path(path).resolve())
    raise FileNotFoundError("Set ISCC to the path of Inno Setup 7 ISCC.exe")


def check_bundle(bundle):
    if not (bundle / "ManboShot.exe").is_file() or not (bundle / "_internal/icon.ico").is_file():
        raise ValueError("Incomplete bundle")
    for path in bundle.rglob("*"):
        if path.is_symlink() or path.name.lower() in {".env", "config.json", "key.txt", "secrets.py"} or path.suffix.lower() == ".log":
            raise ValueError(f"Unexpected file: {path}")


def compile_setup(bundle, output, iscc, previous=None):
    args = [iscc, "/Q", f"/DVersion={VERSION}", f"/DBundle={bundle.resolve()}", f"/DOutput={output}"]
    if previous:
        args.append(f"/DDeltaFrom={previous}")
    subprocess.run([*args, str(ROOT / "ManboShot.iss")], check=True)


def prepare_delta(previous, bundle, stage, iscc, full):
    match = re.fullmatch(r"ManboShot-Portable-(\d+\.\d+\.\d+)\.zip", previous.name)
    if not match:
        raise ValueError("Expected previous portable release archive")
    version = match[1]
    if tuple(map(int, version.split("."))) >= tuple(map(int, VERSION.split("."))):
        return None, None
    old = {}
    with ZipFile(previous) as archive:
        if sum(i.file_size for i in archive.infolist()) > 1024**3:
            raise ValueError("Oversized base release")
        for item in archive.infolist():
            if not item.is_dir() and item.filename.startswith("ManboShot/"):
                old[item.filename[10:]] = hashlib.sha256(archive.read(item)).hexdigest()
    current = {p.relative_to(bundle).as_posix():p for p in bundle.rglob("*") if p.is_file()}
    if not old or not old.keys() <= current.keys():
        return None, None
    base = {}
    for name, path in current.items():
        if name != "ManboShot.exe" and name in old and old[name] == file_sha(path):
            base[name] = old[name]
            continue
        target = stage / "patch" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
    if not base:
        return None, None
    compile_setup(stage / "patch", stage, iscc, version)
    patch = stage / f"ManboShot-Delta-{version}-{VERSION}.exe"
    if patch.stat().st_size >= full.stat().st_size:
        return None, None
    return patch, {"from": version, "base": base}


def package(bundle, target, iscc, previous=None):
    check_bundle(bundle)
    key = signing_key()
    target.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target) as tmp:
        stage = Path(tmp).resolve()
        compile_setup(bundle, stage, iscc)
        installer = stage / f"ManboShot-Setup-{VERSION}.exe"
        portable = stage / f"ManboShot-Portable-{VERSION}.zip"
        with ZipFile(portable, "x", compression=ZIP_DEFLATED) as archive:
            for path in [bundle / "ManboShot.exe", *sorted((bundle / "_internal").rglob("*"))]:
                if path.is_file():
                    archive.write(path, "ManboShot/" + path.relative_to(bundle).as_posix())
        with ZipFile(portable) as archive:
            if archive.testzip() is not None:
                raise ValueError("Archive verification failed")
        files = [installer, portable]
        delta = None
        if previous:
            patch, delta = prepare_delta(previous, bundle, stage, iscc, installer)
            if patch:
                files.append(patch)
        hashes = {file.name: file_sha(file) for file in files}
        payload = json.dumps(dict(version=VERSION, repository=REPOSITORY, artifacts=hashes, delta=delta),
                             sort_keys=True, separators=(",", ":")).encode()
        signed = stage / f"ManboShot-{VERSION}.signed"
        signed.write_bytes(key.sign(payload))
        manifest = stage / f"ManboShot-{VERSION}-SHA256.txt"
        files.append(signed)
        manifest.write_text("".join(f"{file_sha(p)}  {p.name}\n" for p in files), encoding="ascii")
        for file in [*files, manifest]:
            file.replace(target / file.name)
            print(target / file.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--bundle", type=Path, help="Reuse an already built, clean PyInstaller bundle")
    parser.add_argument("--previous", type=Path, help="Previous portable ZIP for a differential installer")
    args = parser.parse_args()
    iscc = compiler()
    if args.bundle:
        package(args.bundle, ROOT / "release", iscc, args.previous)
    else:
        subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests"], cwd=ROOT, check=True)
        with TemporaryDirectory(prefix="manbo-release-") as folder:
            subprocess.run([sys.executable, str(ROOT / "build_exe.py"), "--output-root", folder], cwd=ROOT, check=True)
            package(Path(folder) / "dist/ManboShot", ROOT / "release", iscc, args.previous)
