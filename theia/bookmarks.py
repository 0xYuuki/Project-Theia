import json
import os
import re
import shutil
import subprocess
from contextlib import suppress
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock
from urllib.parse import urlparse

from theia.errors import AssistantError


VALID_NAME = re.compile(r"[a-z0-9][a-z0-9 _-]{0,39}")
VALID_EXE = re.compile(r"[a-zA-Z0-9._-]+")


def validate_target(target):
    clean = target.strip()
    if not clean or len(clean) > 500 or any(ch.isspace() for ch in clean):
        raise AssistantError("Use a clean executable name (e.g. code) or an https:// URL.")
    parsed = urlparse(clean)
    if parsed.scheme in {"http", "https"} and parsed.netloc:
        return ("url", clean)
    if VALID_EXE.fullmatch(clean):
        return ("app", clean)
    raise AssistantError("Use a clean executable name (e.g. code) or an https:// URL.")


class Bookmarks:
    def __init__(self, path):
        self.path = Path(path)
        self.lock = RLock()

    def _read(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _write(self, data):
        temp = None
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with NamedTemporaryFile("w", encoding="utf-8", dir=self.path.parent, delete=False) as f:
                temp = Path(f.name)
                json.dump(data, f, indent=2)
                f.write("\n")
            temp.replace(self.path)
        except OSError as error:
            raise AssistantError("Couldn't save bookmarks.") from error
        finally:
            if temp is not None:
                with suppress(OSError):
                    temp.unlink(missing_ok=True)

    def add(self, name, target):
        key = " ".join(name.casefold().split())
        if not VALID_NAME.fullmatch(key):
            raise AssistantError("Bookmark name must be 1–40 letters, digits, spaces, hyphens, or underscores.")
        kind, clean_target = validate_target(target)
        with self.lock:
            data = self._read()
            data[key] = {"kind": kind, "target": clean_target}
            self._write(data)
        return key, clean_target

    def remove(self, name):
        key = " ".join(name.casefold().split())
        with self.lock:
            data = self._read()
            if key not in data:
                return False
            del data[key]
            self._write(data)
            return True

    def list(self):
        with self.lock:
            return dict(sorted(self._read().items()))

    def get(self, name):
        key = " ".join(name.casefold().split())
        with self.lock:
            entry = self._read().get(key)
        return entry if isinstance(entry, dict) else None

    def launch(self, name):
        entry = self.get(name)
        if entry is None:
            return None
        kind = entry.get("kind")
        target = entry.get("target", "")
        env = {k: v for k, v in os.environ.items() if k != "OPENAI_API_KEY"}
        if kind == "url":
            exe = shutil.which("xdg-open")
            if not exe:
                return f"xdg-open is unavailable to open {name}."
            args = [exe, target]
        else:
            exe = shutil.which(target)
            if not exe:
                return f"{target} is not installed or not in PATH."
            args = [exe]
        try:
            subprocess.Popen(
                args, env=env, start_new_session=True,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except OSError:
            return f"Could not start {name}."
        return f"Launch requested for {name}."
