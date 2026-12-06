from collections import deque
from dataclasses import dataclass, field
from threading import Event, RLock
from time import monotonic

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

    @Slot(object)
    def read_on_ui(self, request):
        if not request.abandoned.is_set() and (request.cancel is None or not request.cancel.is_set()):
            clipboard = QApplication.clipboard()
            if clipboard.mimeData() is not None and clipboard.mimeData().hasText():
                request.text = clipboard.text()
        request.ready.set()
