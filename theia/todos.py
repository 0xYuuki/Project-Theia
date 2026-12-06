import sqlite3
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from theia.errors import AssistantError


@dataclass(frozen=True)
class TodoItem:
    id: int
    created: float
    text: str
    done: bool


class TodoList:
    def __init__(self, path):
        self.path = Path(path)

    @contextmanager
    def database(self):
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.path, timeout=5.0)) as db, db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS todos ("
                    "id INTEGER PRIMARY KEY AUTOINCREMENT, created REAL NOT NULL, text TEXT NOT NULL, done INTEGER NOT NULL DEFAULT 0)"
                )
                yield db
        except (OSError, sqlite3.Error) as error:
            raise AssistantError("Theia couldn't access your to-do list.") from error

    def add(self, text):
        clean = " ".join(text.split()).strip()
        if not clean:
            raise AssistantError("Tell me what task to add.")
        with self.database() as db:
            cur = db.execute("INSERT INTO todos (created, text, done) VALUES (?, ?, 0)", (time.time(), clean))
            return cur.lastrowid

    def list(self, *, include_done=False):
        if not self.path.exists():
            return []
        query = "SELECT id, created, text, done FROM todos"
        if not include_done:
            query += " WHERE done = 0"
        query += " ORDER BY done ASC, id ASC"
        with self.database() as db:
            rows = db.execute(query).fetchall()
        return [TodoItem(r[0], r[1], r[2], bool(r[3])) for r in rows]

    def complete(self, target):
        """Mark a pending task done by 1-based list number or text match. Returns completed TodoItem or None."""
        pending = self.list(include_done=False)
        if not pending:
            return None
        chosen = self._match_item(pending, target)
        if chosen is None:
            return None
        with self.database() as db:
            db.execute("UPDATE todos SET done = 1 WHERE id = ?", (chosen.id,))
        return chosen

    def delete(self, target):
        """Delete a task by integer DB id, 1-based index string, or text match."""
        if isinstance(target, int):
            with self.database() as db:
                cur = db.execute("DELETE FROM todos WHERE id = ?", (target,))
                return cur.rowcount > 0
        items = self.list(include_done=True)
        chosen = self._match_item(items, target)
        if chosen is None:
            return None
        with self.database() as db:
            db.execute("DELETE FROM todos WHERE id = ?", (chosen.id,))
        return chosen

    def clear_completed(self):
        if not self.path.exists():
            return 0
        with self.database() as db:
            cur = db.execute("DELETE FROM todos WHERE done = 1")
            return cur.rowcount

    def clear_all(self):
        if not self.path.exists():
            return 0
        with self.database() as db:
            cur = db.execute("DELETE FROM todos")
            return cur.rowcount

    @staticmethod
    def _match_item(items, target):
        raw = str(target).strip()
        if raw.isdigit():
            idx = int(raw) - 1
            if 0 <= idx < len(items):
                return items[idx]
            return None
        lowered = raw.casefold()
        for item in items:
            if item.text.casefold() == lowered:
                return item
        matches = [item for item in items if lowered in item.text.casefold()]
        return matches[0] if len(matches) == 1 else None
