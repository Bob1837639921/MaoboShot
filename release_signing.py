"""Build-time key management. The Ed25519 seed never enters the repository."""
import base64
import os
from pathlib import Path
import subprocess
from nacl.signing import SigningKey

PUBLIC = Path(__file__).parent / "core" / "release_key.py"


def key_path():
    return Path(os.environ["LOCALAPPDATA"]) / "ManboShotBuild" / "release-key.dpapi"


def protect(data, method):
    command = ("Add-Type -AssemblyName System.Security; "
               "$data=[Convert]::FromBase64String([Console]::ReadLine()); "
               f"$out=[Security.Cryptography.ProtectedData]::{method}($data,$null,'CurrentUser'); "
               "[Console]::Write([Convert]::ToBase64String($out))")
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
                            input=base64.b64encode(data)+b"\n", capture_output=True, check=True)
    return base64.b64decode(result.stdout, validate=True)


def create_key():
    path = key_path()
    if path.exists() or PUBLIC.exists():
        raise RuntimeError("Refusing to overwrite a signing identity")
    key = SigningKey.generate()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(protect(bytes(key), "Protect"))
    PUBLIC.write_text(f'PUBLIC_KEY = bytes.fromhex("{bytes(key.verify_key).hex()}")\n', encoding="ascii")


def signing_key():
    from core.release_key import PUBLIC_KEY
    secret = os.getenv("MANBO_RELEASE_SEED")
    seed = base64.b64decode(secret, validate=True) if secret else protect(key_path().read_bytes(), "Unprotect")
    key = SigningKey(seed)
    if bytes(key.verify_key) != PUBLIC_KEY:
        raise ValueError("Signing key does not match pinned public key")
    return key


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["init", "configure-github"])
    args = parser.parse_args()
    if args.action == "init":
        create_key()
    else:
        from core.version import REPOSITORY
        subprocess.run(["gh", "secret", "set", "MANBO_RELEASE_SEED", "--repo", REPOSITORY, "--env", "manboshot-release"],
                       input=base64.b64encode(bytes(signing_key())), check=True)
