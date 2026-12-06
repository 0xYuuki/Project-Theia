import os
import socket
from contextlib import suppress
from pathlib import Path
from threading import Event, Thread

from PySide6.QtCore import QObject, Signal


VALID_TRIGGERS = {"toggle-record", "hands-free", "show"}


def default_socket_path():
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime and Path(runtime).is_dir():
        return Path(runtime) / "theia-trigger.sock"
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return config / "theia" / "theia-trigger.sock"


class TriggerServer(QObject):
    triggered = Signal(str)

    def __init__(self, parent=None, path=None):
        super().__init__(parent)
        self.path = Path(path) if path is not None else default_socket_path()
        self._stop = Event()
        self._server = None
        self._thread = None

    def start(self):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with suppress(OSError):
            self.path.unlink(missing_ok=True)
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.bind(str(self.path))
        os.chmod(self.path, 0o600)
        sock.listen(4)
        sock.settimeout(0.25)
        self._server = sock
        self._thread = Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self):
        while not self._stop.is_set() and self._server is not None:
            try:
                conn, _ = self._server.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            with conn:
                try:
                    data = conn.recv(64).decode("utf-8", errors="ignore").strip()
                except OSError:
                    continue
                if data in VALID_TRIGGERS:
                    self.triggered.emit(data)

    def stop(self):
        self._stop.set()
        if self._server is not None:
            with suppress(OSError):
                self._server.close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None
        with suppress(OSError):
            self.path.unlink(missing_ok=True)


def send_trigger(command="toggle-record", path=None):
    if command not in VALID_TRIGGERS:
        return False
    target = Path(path) if path is not None else default_socket_path()
    if not target.exists():
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(1.0)
            sock.connect(str(target))
            sock.sendall(command.encode("utf-8"))
        return True
    except OSError:
        return False
