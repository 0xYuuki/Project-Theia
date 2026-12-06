import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from theia.errors import AssistantError


MAX_STEPS = 6


def routine_key(trigger):
    return " ".join(trigger.casefold().split()).rstrip(".!? ")


@dataclass(frozen=True)
class Routine:
    trigger: str
    steps: tuple[str, ...]


class Routines:
    def __init__(self, path):
        self.path = Path(path)

    @contextmanager
    def database(self):
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.path, timeout=5.0)) as db, db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS routines (key TEXT PRIMARY KEY, trigger TEXT, steps TEXT)"
                )
                yield db
        except (OSError, sqlite3.Error) as error:
            raise AssistantError("Theia couldn't access saved routines.") from error

    def save(self, trigger, steps):
        clean_trigger = " ".join(trigger.split()).rstrip(".!? ")
        key = routine_key(clean_trigger)
        clean_steps = [s.strip() for s in steps if s and s.strip()][:MAX_STEPS]
        if not key or len(clean_trigger) > 80 or not clean_steps:
            raise AssistantError("Provide a routine name (1–80 chars) and at least one command step.")
        with self.database() as db:
            db.execute(
                "INSERT OR REPLACE INTO routines(key, trigger, steps) VALUES (?, ?, ?)",
                (key, clean_trigger, json.dumps(clean_steps)),
            )
        return Routine(clean_trigger, tuple(clean_steps))

    def get(self, trigger):
        if not self.path.exists():
            return None
        with self.database() as db:
            row = db.execute(
                "SELECT trigger, steps FROM routines WHERE key = ?",
                (routine_key(trigger),),
            ).fetchone()
        if row is None:
            return None
        try:
            steps = tuple(json.loads(row[1]))
        except (ValueError, TypeError):
            return None
        return Routine(row[0], steps)

    def list(self):
        if not self.path.exists():
            return []
        with self.database() as db:
            rows = db.execute("SELECT trigger, steps FROM routines ORDER BY key").fetchall()
        result = []
        for trig, raw_steps in rows:
            try:
                result.append(Routine(trig, tuple(json.loads(raw_steps))))
            except (ValueError, TypeError):
                continue
        return result

    def delete(self, trigger):
        if not self.path.exists():
            return 0
        with self.database() as db:
            return db.execute("DELETE FROM routines WHERE key = ?", (routine_key(trigger),)).rowcount
