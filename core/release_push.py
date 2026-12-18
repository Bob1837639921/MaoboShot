"""Optional push wakes the GitHub checker. No message ever supplies a download URL."""
import json
import re
import time
import requests

TOPIC = "https://ntfy.sh/manboshot-bob1837639921-stable"


def remember_skip(directory, version):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "skipped-version.txt").write_text(version, encoding="ascii")


def is_skipped(directory, version):
    try:
        return (directory / "skipped-version.txt").read_text(encoding="ascii").strip() == version
    except (OSError, UnicodeError):
        return False


def listen(stop, notify):
    next_allowed = 0
    delay = 5
    while not stop.is_set():
        try:
            with requests.get(TOPIC + "/json", stream=True, timeout=(8, 75)) as response:
                response.raise_for_status()
                for line in response.iter_lines(chunk_size=1):
                    if stop.is_set():
                        return
                    if not line or len(line) > 8192:
                        continue
                    event = json.loads(line)
                    delay = 5
                    if (event.get("event") == "message" and time.monotonic() >= next_allowed
                            and re.fullmatch(r"v\d+\.\d+\.\d+", str(event.get("message", "")))):
                        next_allowed = time.monotonic() + 120
                        notify()
        except (requests.RequestException, ValueError, AttributeError):
            pass
        if stop.wait(delay):
            return
        delay = min(300, delay * 2)
