import json
from collections import deque
from dataclasses import dataclass, field
from threading import Event, RLock
from time import monotonic
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from PySide6.QtCore import QObject, Signal, Slot
from PySide6.QtWidgets import QApplication

from theia.errors import AssistantError, OperationCancelled


class ClipboardRing:
    """In-memory only history of recent clipboard text entries (never persisted to disk)."""

    def __init__(self, maxlen=5):
        self._items = deque(maxlen=maxlen)
        self._lock = RLock()

    def push(self, text):
        clean = (text or "").strip()
        if not clean or len(clean) > 4000:
            return
        with self._lock:
            if self._items and self._items[0] == clean:
                return
            self._items.appendleft(clean)

    def items(self):
        with self._lock:
            return list(self._items)

    def get(self, index_one_based):
        with self._lock:
            idx = index_one_based - 1
            if 0 <= idx < len(self._items):
                return self._items[idx]
            return None

    def clear(self):
        with self._lock:
            self._items.clear()


@dataclass
class ClipboardRequest:
    cancel: object
    write_text: str = None
    ready: Event = field(default_factory=Event)
    abandoned: Event = field(default_factory=Event)
    text: str = ""


class ClipboardReader(QObject):
    requested = Signal(object)

    def __init__(self, parent):
        super().__init__(parent)
        self.requested.connect(self.read_on_ui)

    def read(self, cancel=None):
        request = ClipboardRequest(cancel)
        deadline = monotonic() + 3
        self.requested.emit(request)
        while not request.ready.wait(0.05):
            if cancel is not None and cancel.is_set():
                request.abandoned.set()
                raise OperationCancelled
            if monotonic() >= deadline:
                request.abandoned.set()
                raise AssistantError("Theia couldn't read the clipboard. Try copying the text again.")
        return request.text

    def write(self, text, cancel=None):
        request = ClipboardRequest(cancel, write_text=text)
        deadline = monotonic() + 3
        self.requested.emit(request)
        while not request.ready.wait(0.05):
            if cancel is not None and cancel.is_set():
                request.abandoned.set()
                raise OperationCancelled
            if monotonic() >= deadline:
                request.abandoned.set()
                raise AssistantError("Theia couldn't update the clipboard.")

    @Slot(object)
    def read_on_ui(self, request):
        if not request.abandoned.is_set() and (request.cancel is None or not request.cancel.is_set()):
            clipboard = QApplication.clipboard()
            if request.write_text is not None:
                clipboard.setText(request.write_text)
                request.text = request.write_text
            elif clipboard.mimeData() is not None and clipboard.mimeData().hasText():
                request.text = clipboard.text()
        request.ready.set()


_TRACKING_PARAM_PREFIXES = ("utm_", "mtm_", "pk_")
_TRACKING_PARAMS = {"fbclid", "gclid", "dclid", "msclkid", "mc_cid", "mc_eid", "igshid", "ref_src"}


def clipboard_stats_reply(text):
    """Return offline character, word, and line counts for clipboard text."""
    if not text or not text.strip():
        raise AssistantError("Your clipboard is empty.")
    chars = len(text)
    words = len(text.split())
    lines = len(text.splitlines())
    return f"Clipboard contains {words} word{'s' if words != 1 else ''}, {chars} characters, and {lines} line{'s' if lines != 1 else ''}."


def format_clipboard_json(text):
    """Validate and pretty-print JSON from clipboard text."""
    if not text or not text.strip():
        raise AssistantError("Copy some JSON text first.")
    try:
        parsed = json.loads(text)
    except ValueError as error:
        raise AssistantError("Clipboard text is not valid JSON.") from error
    return json.dumps(parsed, indent=2, ensure_ascii=False)


def clean_clipboard_url(text):
    """Strip common tracking query parameters from a copied http(s) URL."""
    clean = (text or "").strip()
    parsed = urlparse(clean)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise AssistantError("Copy an http:// or https:// URL first.")
    kept = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if not k.casefold().startswith(_TRACKING_PARAM_PREFIXES) and k.casefold() not in _TRACKING_PARAMS
    ]
    cleaned_query = urlencode(kept, doseq=True)
    return urlunparse(parsed._replace(query=cleaned_query))
