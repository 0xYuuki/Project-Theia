import sqlite3
import time
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path

from theia.errors import AssistantError


class FocusLog:
    def __init__(self, path):
        self.path = Path(path)

    @contextmanager
    def database(self):
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.path, timeout=5.0)) as db, db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS focus_sessions ("
                    "id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT NOT NULL, minutes INTEGER NOT NULL, ts REAL NOT NULL)"
                )
                yield db
        except (OSError, sqlite3.Error) as error:
            raise AssistantError("Theia couldn't access focus session logs.") from error

    def record(self, minutes=25, *, now=None):
        now = time.time() if now is None else now
        day = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
        with self.database() as db:
            db.execute("INSERT INTO focus_sessions(day, minutes, ts) VALUES (?, ?, ?)", (day, int(minutes), now))

    def today_summary(self, *, now=None):
        if not self.path.exists():
            return 0, 0
        now = time.time() if now is None else now
        day = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
        with self.database() as db:
            row = db.execute(
                "SELECT COUNT(*), COALESCE(SUM(minutes), 0) FROM focus_sessions WHERE day = ?",
                (day,),
            ).fetchone()
        return int(row[0]), int(row[1])
