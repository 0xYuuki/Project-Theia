import os
import re
import shutil
import sqlite3
import subprocess
import time
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timedelta
from html import escape
from pathlib import Path

from theia.errors import AssistantError


DURATION = re.compile(r"(\d{1,6}|[a-z]+)\s*(seconds?|secs?|minutes?|mins?|hours?|hrs?)")
CLOCK = re.compile(r"(\d{1,2})(?::(\d{2}))?\s*(a\.?\s*m\.?|p\.?\s*m\.?)?")
NUMBERS = {
    word: number for number, word in enumerate(
        "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
        "fifteen sixteen seventeen eighteen nineteen twenty".split()
    )
}
DURATION_WORDS = {**NUMBERS, "a": 1, "an": 1}


@dataclass(frozen=True)
class Reminder:
    id: int
    due: float
    label: str
    recurrence: str = ""


def next_occurrence(due, recurrence, now=None):
    now = time.time() if now is None else now
    dt = datetime.fromtimestamp(due)
    while True:
        if recurrence == "daily":
            dt += timedelta(days=1)
        elif recurrence == "weekdays":
            dt += timedelta(days=1)
            while dt.weekday() >= 5:
                dt += timedelta(days=1)
        elif recurrence == "weekly":
            dt += timedelta(weeks=1)
        else:
            return None
        if dt.timestamp() > now:
            return dt.timestamp()


class Reminders:
    def __init__(self, path):
        self.path = Path(path)
        self.last_fired = None

    @contextmanager
    def database(self, *, create=False):
        try:
            if create:
                self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            uri = self.path.resolve().as_uri() + ("?mode=rwc" if create else "?mode=rw")
            with closing(sqlite3.connect(uri, timeout=5.0, uri=True)) as connection, connection:
                if create:
                    connection.execute(
                        "CREATE TABLE IF NOT EXISTS reminders("
                        "id INTEGER PRIMARY KEY AUTOINCREMENT, due REAL NOT NULL, "
                        "label TEXT NOT NULL, recurrence TEXT NOT NULL DEFAULT '')"
                    )
                cols = {row[1] for row in connection.execute("PRAGMA table_info(reminders)").fetchall()}
                if "recurrence" not in cols:
                    connection.execute("ALTER TABLE reminders ADD COLUMN recurrence TEXT NOT NULL DEFAULT ''")
                yield connection
        except (OSError, sqlite3.Error) as error:
            raise AssistantError("Theia couldn't access the local reminders. Check the configuration folder.") from error

    def add(self, due, label, *, recurrence=""):
        with self.database(create=True) as db:
            cur = db.execute("INSERT INTO reminders(due, label, recurrence) VALUES (?, ?, ?)", (due, label, recurrence))
            return cur.lastrowid

    def pending(self):
        if not self.path.exists():
            return []
        with self.database() as db:
            rows = db.execute("SELECT id, due, label, recurrence FROM reminders ORDER BY due, id").fetchall()
        return [Reminder(*row) for row in rows]

    def cancel(self, reminder_id):
        if not self.path.exists():
            return
        with self.database() as db:
            db.execute("DELETE FROM reminders WHERE id = ?", (reminder_id,))

    def cancel_matching(self, query):
        term = " ".join(query.split()).strip().casefold()
        alt = re.sub(r"^(?:the|my|a)\s+", "", term)
        if not term or not self.path.exists():
            return []
        with self.database() as db:
            rows = db.execute("SELECT id, due, label, recurrence FROM reminders ORDER BY due, id").fetchall()
            matches = [
                Reminder(*row) for row in rows
                if term in row[2].casefold() or (alt and alt in row[2].casefold())
            ]
            if not matches:
                return []
            db.executemany("DELETE FROM reminders WHERE id = ?", [(item.id,) for item in matches])
            return matches

    def cancel_last(self):
        if not self.path.exists():
            return None
        with self.database() as db:
            row = db.execute("SELECT id, due, label, recurrence FROM reminders ORDER BY id DESC LIMIT 1").fetchone()
            if row is None:
                return None
            db.execute("DELETE FROM reminders WHERE id = ?", (row[0],))
            return Reminder(*row)

    def cancel_all(self):
        if not self.path.exists():
            return 0
        with self.database() as db:
            return db.execute("DELETE FROM reminders").rowcount

    def take_due(self, now=None):
        if not self.path.exists():
            return []
        now = time.time() if now is None else now
        with self.database() as db:
            rows = db.execute(
                "DELETE FROM reminders WHERE due <= ? RETURNING id, due, label, recurrence",
                (now,),
            ).fetchall()
            items = sorted((Reminder(*row) for row in rows), key=lambda item: (item.due, item.id))
            for item in items:
                if item.recurrence:
                    nxt = next_occurrence(item.due, item.recurrence, now=now)
                    if nxt is not None:
                        db.execute(
                            "INSERT INTO reminders(due, label, recurrence) VALUES (?, ?, ?)",
                            (nxt, item.label, item.recurrence),
                        )
        if items:
            self.last_fired = items[-1]
        return items

    def snooze_last(self, minutes=10, *, now=None):
        if self.last_fired is None:
            return None
        now = time.time() if now is None else now
        due = now + max(1, minutes) * 60
        label = self.last_fired.label
        self.add(due, label)
        return Reminder(0, due, label)


def format_due(timestamp, time_format):
    when = datetime.fromtimestamp(timestamp)
    clock = when.strftime("%I:%M %p").lstrip("0") if time_format == 12 else when.strftime("%H:%M")
    return f"{clock} on {when:%b %d}"


def duration_seconds(text):
    match = DURATION.fullmatch(text)
    if match is None:
        return 0
    value, unit = match.groups()
    amount = int(value) if value.isdigit() else DURATION_WORDS.get(value, 0)
    seconds = amount * {"s": 1, "m": 60, "h": 3600}[unit[0]]
    return seconds if seconds <= 366 * 86400 else 0


def next_clock_time(text, now):
    match = CLOCK.fullmatch(text)
    if match is None:
        return None
    raw_hour, raw_minute, period = match.groups()
    hour, minute = int(raw_hour), int(raw_minute or 0)
    if period:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if period.startswith("p") else 0)
    elif hour > 23:
        return None
    if minute > 59:
        return None

    due = datetime.fromtimestamp(now).replace(hour=hour, minute=minute, second=0, microsecond=0)
    if due.timestamp() <= now:
        due += timedelta(days=1)
    return due.timestamp()


SET_TIMER = re.compile(r"set (?:a )?timer(?: for (.+))?", re.IGNORECASE)
REMIND = re.compile(r"remind me(?: (.+))?", re.IGNORECASE)
RECURRING = re.compile(
    r"every (day|daily|weekday|weekdays|week|weekly) (at .+?)(?: to (.{1,240}))?",
    re.IGNORECASE,
)
WHEN = re.compile(r"(at|in) (.+?)(?: to (.{1,240}))?", re.IGNORECASE)
INVERTED_WHEN = re.compile(r"to (.{1,240})\s+(at|in)\s+(.+)", re.IGNORECASE)
PERIOD = r"[ap]\.?\s*m\.?"
NEW_QUESTION = re.compile(r"(?:what|when|where|how|why|who|can|could|is|are|tell|explain|resume|let['’]s continue)\b")
EXPLICIT_COMMANDS = {
    "clear chat", "clear conversation", "clear history", "reset conversation", "new chat",
    "read my notes", "list notes", "show notes", "show my notes", "read notes",
    "clear notes", "clear my notes", "delete notes", "delete all notes",
    "delete last note", "delete my last note", "remove last note", "undo last note",
}
PERIOD_QUESTION = "Did you mean AM or PM? You can also say morning or evening."


def _is_plausible_when(preposition, expr):
    lower = expr.strip().casefold()
    if preposition.casefold() == "in":
        return duration_seconds(lower) > 0
    if preposition.casefold() == "at":
        hour, sep, suffix = lower.partition(" ")
        if hour in NUMBERS:
            lower = str(NUMBERS[hour]) + sep + suffix
        if re.fullmatch(r"[0-9]{1,2}", lower) and 1 <= int(lower) <= 12:
            return True
        return next_clock_time(lower, 0) is not None
    return False


@dataclass
class ReminderDraft:
    kind: str
    when: str = ""
    label: str = ""
    missing: str = ""
    expires: float = 0.0
    recurrence: str = ""


class ReminderTurn:
    def __init__(self):
        self.draft = None

    @property
    def transcription_prompt(self):
        if self.draft is not None and self.draft.missing == "period" and self.draft.expires > time.time():
            return "AM. PM. In the morning. In the evening."
        return ""

    def reply(self, command, reminders, time_format, *, now=None):
        now = time.time() if now is None else now
        draft, self.draft = self.draft, None
        lower = command.casefold().rstrip(".!? ")
        if lower in {
            "list reminders", "show reminders", "list timers", "show timers",
            "what are my reminders", "what reminders do i have", "check reminders",
            "check timers", "my reminders", "view reminders",
        }:
            pending = reminders.pending()
            if not pending:
                return "You have no pending timers or reminders."
            lines = [f"{item.label} at {format_due(item.due, time_format)}" for item in pending[:8]]
            if len(pending) > len(lines):
                lines.append(f"See Reminders for all {len(pending)} pending items.")
            return "\n".join(lines)
        if lower in {"cancel last reminder", "cancel my last reminder", "delete last reminder", "delete my last reminder"}:
            removed = reminders.cancel_last()
            if removed is None:
                return "You have no pending timers or reminders to cancel."
            return f"Cancelled reminder: {removed.label}."
        if lower in {"cancel reminder", "cancel my reminder", "delete reminder", "delete my reminder"}:
            return (
                "Which reminder should I cancel? Say 'list reminders', 'cancel last reminder', "
                "or 'cancel my reminder about ...'."
            )
        if match := re.fullmatch(
            r"(?:cancel|delete|remove) (?:my |the )?reminders?(?: about| for| titled)? (.+)",
            command.rstrip(".!? "),
            re.IGNORECASE,
        ):
            query = match[1].strip()
            if query.casefold() not in {"all", "everything"}:
                removed = reminders.cancel_matching(query)
                if not removed:
                    return f"I couldn't find any pending reminder matching “{query}”."
                if len(removed) == 1:
                    return f"Cancelled reminder: {removed[0].label}."
                return f"Cancelled {len(removed)} matching reminders."
        if snooze_match := re.fullmatch(r"snooze(?:\s+(?:for\s+)?(.+))?", lower):
            mins = 10
            if snooze_match[1]:
                secs = duration_seconds(snooze_match[1])
                if secs:
                    mins = max(1, round(secs / 60))
                else:
                    return "Say snooze or snooze for 10 minutes."
            snoozed = reminders.snooze_last(mins, now=now)
            if snoozed is None:
                return "There is no recent reminder to snooze."
            return f"Snoozed {snoozed.label} until {format_due(snoozed.due, time_format)}."
        if timer := SET_TIMER.fullmatch(command):
            draft = ReminderDraft("timer", when=timer[1] or "")
        elif reminder := REMIND.fullmatch(command):
            draft = ReminderDraft("reminder")
            body = reminder[1] or ""
            if rec := RECURRING.fullmatch(body):
                freq = rec[1].casefold()
                draft.recurrence = (
                    "daily" if freq in {"day", "daily"}
                    else "weekdays" if freq.startswith("weekday")
                    else "weekly"
                )
                draft.when = rec[2]
                draft.label = rec[3] or ""
            elif request := WHEN.fullmatch(body):
                draft.when = f"{request[1]} {request[2]}"
                draft.label = request[3] or ""
            elif body and (inv := INVERTED_WHEN.fullmatch(body)) and _is_plausible_when(inv[2], inv[3]):
                draft.label = inv[1].strip()
                draft.when = f"{inv[2]} {inv[3]}".strip()
            elif body and body.casefold().startswith("to "):
                draft.label = body[3:][:240]
            elif body and (near := re.fullmatch(r"of (\w{1,10})", body, re.IGNORECASE)):
                number = near[1].casefold()
                if number in NUMBERS or re.fullmatch(r"[0-9]{1,2}", number):
                    draft.when = f"at {number}"
        elif draft is None or draft.expires <= now:
            return None
        elif lower in {"cancel that", "never mind", "nevermind"}:
            return "Okay, I didn't set it."
        elif draft.missing == "period" and (period := re.fullmatch(f"({PERIOD})(?: please)?", lower)):
            draft.when = f"{draft.when} {period[1]}"
        elif draft.missing == "period" and (period := re.fullmatch(r"(?:in the )?(morning|evening)", lower)):
            draft.when += " am" if period[1] == "morning" else " pm"
        elif draft.missing == "period" and len(lower.split()) == 1:
            return self.ask(draft, "period", PERIOD_QUESTION, now)
        elif (
            draft.missing == "label"
            and not NEW_QUESTION.match(lower)
            and lower not in EXPLICIT_COMMANDS
            and not re.match(r"^(?:(?:take|add|save)(?: a)? note(?::|\s+to)?|note:|note to self:?)\s+", lower)
            and len(command) <= 240
        ):
            draft.label = command[3:] if lower.startswith("to ") else command
        elif draft.missing == "time" and draft.kind == "reminder":
            if match := WHEN.fullmatch(command):
                draft.when = f"{match[1]} {match[2]}"
                draft.label = match[3] or draft.label
            elif duration_seconds(lower):
                draft.when = f"in {command}"
            elif _is_plausible_when("at", command):
                draft.when = f"at {command}"
            else:
                return None
        elif draft.kind == "timer" and duration_seconds(lower):
            draft.when = command
        else:
            return None

        if draft.kind == "timer":
            seconds = duration_seconds(draft.when.casefold())
            if seconds:
                due = now + seconds
                reminders.add(due, "Timer finished")
                return f"Timer set for {draft.when}. It'll go off at {format_due(due, time_format)}."
            return self.ask(draft, "time", "How long? Say a duration like 10 minutes.", now)

        when = draft.when.casefold()
        if when.startswith("at "):
            clock = when[3:]
            hour, sep, suffix = clock.partition(" ")
            if hour in NUMBERS:
                clock = str(NUMBERS[hour]) + sep + suffix
            if re.fullmatch(r"[0-9]{1,2}", clock) and 1 <= int(clock) <= 12:
                return self.ask(draft, "period", PERIOD_QUESTION, now)
            due = next_clock_time(clock, now)
        elif when.startswith("in "):
            seconds = duration_seconds(when[3:])
            due = now + seconds if seconds else None
        else:
            due = None
        if due is None:
            return self.ask(draft, "time", "Give me a time like 6 PM or a duration like 20 minutes.", now)
        if not draft.label:
            return self.ask(draft, "label", "What should I remind you about?", now)
        if draft.recurrence:
            reminders.add(due, draft.label, recurrence=draft.recurrence)
            freq_label = {"daily": "every day", "weekdays": "every weekday", "weekly": "every week"}[draft.recurrence]
            return f"I'll remind you to {draft.label} {freq_label}, starting at {format_due(due, time_format)}."
        reminders.add(due, draft.label)
        return f"I'll remind you to {draft.label} at {format_due(due, time_format)}."

    def ask(self, draft, missing, question, now):
        draft.missing = missing
        draft.expires = now + 60
        self.draft = draft
        return question


def reminder_reply(command, reminders, time_format, *, now=None):
    return ReminderTurn().reply(command, reminders, time_format, now=now)


def send_notification(label):
    executable = shutil.which("notify-send")
    if executable:
        env = {key: value for key, value in os.environ.items() if key != "OPENAI_API_KEY"}
        with suppress(OSError, subprocess.SubprocessError):
            subprocess.run(
                [executable, "--app-name=Theia", "--", "Theia reminder", escape(label)],
                timeout=3, check=True, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
