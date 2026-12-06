import sqlite3
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from theia.errors import AssistantError


MAX_FACT_LEN = 240
MAX_FACTS = 30


@dataclass(frozen=True)
class MemoryFact:
    id: int
    created: float
    fact: str


class Memory:
    def __init__(self, path):
        self.path = Path(path)

    @contextmanager
    def database(self):
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.path, timeout=5.0)) as db, db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS memory ("
                    "id INTEGER PRIMARY KEY AUTOINCREMENT, created REAL NOT NULL, fact TEXT NOT NULL)"
                )
                yield db
        except (OSError, sqlite3.Error) as error:
            raise AssistantError("Theia couldn't access personal memory.") from error

    def remember(self, fact):
        clean = " ".join(fact.split()).strip()
        if not clean or len(clean) > MAX_FACT_LEN:
            raise AssistantError(f"Memory facts must be between 1 and {MAX_FACT_LEN} characters.")
        with self.database() as db:
            existing = db.execute("SELECT id, fact FROM memory").fetchall()
            lowered = clean.casefold()
            for row_id, existing_fact in existing:
                if existing_fact.casefold() == lowered:
                    return False
            db.execute("INSERT INTO memory (created, fact) VALUES (?, ?)", (time.time(), clean))
            overflow = len(existing) + 1 - MAX_FACTS
            if overflow > 0:
                db.execute(
                    "DELETE FROM memory WHERE id IN (SELECT id FROM memory ORDER BY id ASC LIMIT ?)",
                    (overflow,),
                )
            return True

    def list(self):
        if not self.path.exists():
            return []
        with self.database() as db:
            rows = db.execute("SELECT id, created, fact FROM memory ORDER BY id ASC").fetchall()
        return [MemoryFact(*row) for row in rows]

    def forget(self, query):
        term = " ".join(query.split()).strip().casefold()
        if not term or not self.path.exists():
            return 0
        with self.database() as db:
            rows = db.execute("SELECT id, fact FROM memory").fetchall()
            matches = [(row_id,) for row_id, fact in rows if term in fact.casefold()]
            if not matches:
                return 0
            db.executemany("DELETE FROM memory WHERE id = ?", matches)
            return len(matches)

    def clear(self):
        if not self.path.exists():
            return 0
        with self.database() as db:
            return db.execute("DELETE FROM memory").rowcount

    def as_context(self):
        return [item.fact for item in self.list()]
