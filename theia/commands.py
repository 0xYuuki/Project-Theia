import ast
import math
import operator
import os
import re
import shutil
import socket
import subprocess
import time
from datetime import datetime
from difflib import get_close_matches
from pathlib import Path

import psutil

from theia.conversions import convert_reply, date_math_reply, timezone_reply
from theia.desktop import (
    adjust_brightness, bluetooth_control, check_services_reply, color_scheme_control, get_brightness, lock_screen,
    media_control, save_screenshot_file, set_brightness, wifi_control,
)
from theia.devtools import devtools_reply
from theia.preferences import DEFAULT_TIME_FORMAT


APPS = {
    "firefox": ("firefox",),
    "files": ("xdg-open", str(Path.home())),
    "terminal": ("ptyxis", "gnome-terminal", "konsole", "xfce4-terminal"),
    "calculator": ("gnome-calculator", "kcalc", "mate-calc"),
    "editor": ("gnome-text-editor", "gedit", "kate", "kwrite"),
    "settings": ("gnome-control-center", "systemsettings"),
}

APP_ALIASES = {
    "browser": "firefox",
    "web browser": "firefox",
    "file manager": "files",
    "calc": "calculator",
    "text editor": "editor",
    "system settings": "settings",
}

_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS = {ast.UAdd: operator.pos, ast.USub: operator.neg}


def _clean_env():
    return {key: value for key, value in os.environ.items() if key != "OPENAI_API_KEY"}

TIME_FORMAT_REQUEST = re.compile(
    r"(?:please )?(?:(?:can|could|would) you )?(?:always )?"
    r"(?:adjust|change|set|switch|use|say|remember to use)"
    r"(?: it| (?:(?:my|the) )?time(?: format)?)?(?: in| to)? (?:a )?"
    r"(12|24|twelve|twenty[- ]four)[ \-–‑]*(?:hours?|hrs?|h)"
    r"(?: format| time(?: format)?| clock)?"
    r"(?: (?:every ?time|whenever) i ask(?: you)?(?: what time it is| for the time)?| from now on| always)?"
)


def system_usage():
    return psutil.cpu_percent(), psutil.virtual_memory().percent, psutil.disk_usage("/").percent


def launch(name):
    if name not in APPS:
        return "Available apps: " + ", ".join(APPS) + "."
    # Files uses a fixed argument. Other entries are executable fallbacks.
    candidates = APPS[name][:1] if name == "files" else APPS[name]
    for candidate in candidates:
        executable = shutil.which(candidate)
        if executable:
            args = APPS[name][1:] if name == "files" else ()
            try:
                subprocess.Popen(
                    [executable, *args], env=_clean_env(), start_new_session=True,
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
            except OSError:
                return f"Could not start {name}."
            return f"Launch requested for {name}."
    return f"{name.capitalize()} is unavailable. Install an approved desktop app and try again."


def pipewire_volume():
    executable = shutil.which("wpctl")
    if not executable:
        return None
    try:
        result = subprocess.run(
            [executable, "get-volume", "@DEFAULT_AUDIO_SINK@"],
            capture_output=True, text=True, check=True, timeout=2, env=_clean_env(),
        )
        line = result.stdout.strip()
        parts = line.split()
        if len(parts) >= 2 and parts[0] == "Volume:":
            vol = round(float(parts[1]) * 100)
            muted = "[MUTED]" in line
            return vol, muted
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return None


def set_pipewire_volume(arg):
    executable = shutil.which("wpctl")
    if not executable:
        return "Audio volume control is unavailable."
    try:
        subprocess.run(
            [executable, "set-volume", "@DEFAULT_AUDIO_SINK@", arg],
            check=True, timeout=2, env=_clean_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        info = pipewire_volume()
        if info is not None:
            vol, muted = info
            status = " (muted)" if muted else ""
            return f"Volume is now {vol}%{status}."
        return "Volume adjusted."
    except (OSError, subprocess.SubprocessError):
        return "Couldn't adjust volume."


def set_pipewire_mute(mute=True):
    executable = shutil.which("wpctl")
    if not executable:
        return "Audio mute control is unavailable."
    try:
        subprocess.run(
            [executable, "set-mute", "@DEFAULT_AUDIO_SINK@", "1" if mute else "0"],
            check=True, timeout=2, env=_clean_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        return "Audio muted." if mute else "Audio unmuted."
    except (OSError, subprocess.SubprocessError):
        return "Couldn't change mute status."


def _eval_math_node(node):
    if isinstance(node, ast.Expression):
        return _eval_math_node(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        if abs(node.value) > 1e12:
            raise ValueError("Number too large")
        return node.value
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return _UNARY_OPS[type(node.op)](_eval_math_node(node.operand))
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        left = _eval_math_node(node.left)
        right = _eval_math_node(node.right)
        if isinstance(node.op, ast.Pow) and (abs(right) > 100 or abs(left) > 1e6):
            raise ValueError("Exponent too large")
        result = _BIN_OPS[type(node.op)](left, right)
        if isinstance(result, complex) or not math.isfinite(result) or abs(result) > 1e15:
            raise ValueError("Result out of range")
        return result
    raise ValueError("Unsupported expression")


def safe_math_reply(command):
    explicit = False
    expr = command
    if match := re.fullmatch(r"(?:calculate|calc|compute|evaluate)\s+(.+)", command):
        expr = match[1]
        explicit = True
    elif match := re.fullmatch(r"what(?:'s|’s| is)\s+(.+)", command):
        expr = match[1]
        explicit = True
    if len(expr) > 120:
        return None
    if pct := re.fullmatch(r"(\d+(?:\.\d+)?)\s*(?:%|percent)\s+of\s+(\d+(?:\.\d+)?)", expr):
        value = (float(pct[1]) / 100.0) * float(pct[2])
        formatted = int(value) if value == int(value) else round(value, 6)
        return f"The result is {formatted:g}."
    normalized = expr
    for phrase, sym in (
        ("multiplied by", "*"),
        ("divided by", "/"),
        ("to the power of", "**"),
        ("plus", "+"),
        ("minus", "-"),
        ("times", "*"),
        ("over", "/"),
        ("modulo", "%"),
        ("mod", "%"),
    ):
        normalized = re.sub(rf"\b{phrase}\b", f" {sym} ", normalized)
    normalized = re.sub(r"(?<=\d)\s*x\s*(?=\d)", " * ", normalized)
    if not explicit and not re.search(r"[+\-*/%]", normalized):
        return None
    if not re.fullmatch(r"[0-9+\-*/%().\s]+", normalized):
        return None
    try:
        tree = ast.parse(normalized.strip(), mode="eval")
        value = _eval_math_node(tree)
    except ZeroDivisionError:
        return "Cannot divide by zero."
    except (SyntaxError, ValueError, TypeError, OverflowError):
        return None
    if isinstance(value, float):
        rounded = round(value, 8)
        if rounded == int(rounded):
            value = int(rounded)
        else:
            value = rounded
    return f"The result is {value:g}."


def _format_uptime(seconds):
    total_minutes = max(0, int(seconds // 60))
    days, rem_minutes = divmod(total_minutes, 1440)
    hours, minutes = divmod(rem_minutes, 60)

    def unit(val, name):
        return f"{val} {name}" if val == 1 else f"{val} {name}s"

    parts = []
    if days > 0:
        parts.append(unit(days, "day"))
    if hours > 0 or days > 0:
        parts.append(unit(hours, "hour"))
    parts.append(unit(minutes, "minute"))
    if len(parts) == 1:
        return f"System uptime is {parts[0]}."
    if len(parts) == 2:
        return f"System uptime is {parts[0]} and {parts[1]}."
    return f"System uptime is {parts[0]}, {parts[1]}, and {parts[2]}."


def network_reply():
    stats = psutil.net_if_stats()
    addrs = psutil.net_if_addrs()
    active = []
    for iface, entries in addrs.items():
        if iface == "lo":
            continue
        iface_stat = stats.get(iface)
        if iface_stat is not None and not iface_stat.isup:
            continue
        for addr in entries:
            if addr.family == socket.AF_INET and addr.address and not addr.address.startswith("127."):
                active.append(f"{iface}: {addr.address}")
    host = socket.gethostname()
    if active:
        return f"Hostname is {host}. Active IPv4: " + ", ".join(active) + "."
    return f"Hostname is {host}. No active non-loopback network connection detected."


def top_processes_reply():
    items = []
    for proc in psutil.process_iter(["name", "memory_info"]):
        try:
            info = proc.info
            mem = info.get("memory_info")
            name = info.get("name")
            if mem is not None and name:
                items.append((mem.rss, name))
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    if not items:
        return "Couldn't read running process memory usage."
    top = sorted(items, reverse=True)[:3]
    summary = ", ".join(f"{name} ({rss / (1024 ** 2):.0f} MiB)" for rss, name in top)
    return f"Top memory processes: {summary}."


def normalize_command(message, *, preserve_case=False):
    command = " ".join((message if preserve_case else message.casefold()).split())
    command = re.sub(r"^(?:(?:hello|hey|hi)[, ]+)?(?:theia|thea|jarvis)(?: *[,.!:] *| +)", "", command,
                     flags=re.IGNORECASE)
    command = re.sub(r"^(?:please\s+|(?:can|could|would)\s+you\s+(?:please\s+)?)", "", command, flags=re.IGNORECASE)
    return command.rstrip(".!? ")


_HELP_TOPICS = {
    "system": (
        "System & hardware: check CPU, RAM, disk, battery, uptime, IP, top processes, "
        "set volume to 50%, mute/unmute, dark/light mode, turn wifi/bluetooth on/off, lock screen, suspend/reboot/shutdown."
    ),
    "tasks": (
        "Tasks, notes & reminders: add task ..., show my tasks, complete task 1, "
        "take a note: ..., read my notes, remind me in 20 minutes to ..., start pomodoro, focus stats, undo."
    ),
    "files": (
        "Files & knowledge: drop/attach a PDF/TXT/MD file, index folder ~/Notes, "
        "search docs for ..., ask my docs ..., bookmark docs as https://..., export chat."
    ),
    "clipboard": (
        "Clipboard tools: explain the text I copied, clipboard word count, format json in clipboard, "
        "clean url in clipboard, show clipboard history, explain clipboard item 2, explain my screen."
    ),
    "focus": (
        "Focus & time: start pomodoro, take a break, focus stats, start stopwatch, lap, stop stopwatch, "
        "what time is it in Tokyo, convert 5 km to miles, how many days until Dec 25."
    ),
    "shortcuts": (
        "Shortcuts: Ctrl+K command palette, Ctrl+Space record/stop, Ctrl+H hands-free, "
        "Ctrl+M speak replies, Ctrl+Shift+S stop speaking, Ctrl+L clear chat, Esc cancel."
    ),
    "voice": (
        "Voice controls: list voices, switch voice to ..., preview voice, speak replies, "
        "hands-free mode, audio chimes, custom routines (create routine ...), save speech: ...."
    ),
    "dev": (
        "Developer utilities: generate uuid, generate password, base64 encode/decode ..., "
        "sha256 ..., url encode/decode ..., check port 11434, check services, take screenshot."
    ),
}


def local_reply(message, launcher=launch, *, preferences=None, recorded=False, bookmarks=None):
    command = normalize_command(message)
    if preferences is not None:
        if command in {"what time format are you using", "what time format do you use"}:
            return f"I'm using {preferences.time_format}-hour time."
        if match := TIME_FORMAT_REQUEST.fullmatch(command):
            time_format = 12 if match[1] in ("12", "twelve") else 24
            preferences.set_time_format(time_format)
            return f"I'll use {time_format}-hour time from now on."
        if re.fullmatch(r"(?:please )?(?:remember that i prefer|use|give me) short(?:er)? (?:answers|replies)", command):
            preferences.set("answer_length", "short")
            return "I'll keep my answers short."
        if command in {"use default answer length", "forget my answer length preference"}:
            preferences.set("answer_length", "default")
            return "I'll use my usual answer length."
        if match := re.fullmatch(r"(?:please )?speak (?:a little )?(slower|faster)", command):
            speed = match[1]
            preferences.set("speaking_speed", speed)
            return f"I'll speak {speed}."
        if command in {"use normal speaking speed", "speak at your normal speed", "forget my speaking speed preference"}:
            preferences.set("speaking_speed", "normal")
            return "I'll speak at my usual speed."
    if command in {"help", "commands"}:
        return (
            "Try check CPU, check RAM, check disk, check battery, check uptime, check IP, top processes, "
            "what time is it, what day is it, check volume, set volume to 50%, take a note: ..., "
            "add task ..., set a timer for 10 minutes, calculate 15% of 240, clear chat, "
            "or open firefox, files, terminal, calculator, editor, or settings. "
            "Say 'help system', 'help tasks', 'help focus', 'help files', 'help clipboard', 'help dev', 'help voice', or 'help shortcuts' for more."
        )
    if topic_match := re.fullmatch(
        r"help (?:with )?(system|tasks|todos|notes|reminders|files|docs|clipboard|focus|time|shortcuts|voice|dev|tools|coding)",
        command,
    ):
        topic = topic_match[1]
        alias = {"todos": "tasks", "notes": "tasks", "reminders": "tasks", "docs": "files", "time": "focus", "tools": "dev", "coding": "dev"}.get(topic, topic)
        return _HELP_TOPICS[alias]
    if command.startswith("open "):
        app = re.sub(r"^(?:the|a|my)\s+", "", command[5:].strip())
        app = APP_ALIASES.get(app, app)
        if bookmarks is not None and app not in APPS:
            if launched := bookmarks.launch(app):
                return launched
        extra = list(bookmarks.list().keys()) if bookmarks is not None else []
        if recorded and app not in APPS and re.fullmatch(r"[a-z0-9]+(?: [a-z0-9]+)?", app):
            candidates = get_close_matches(app.replace(" ", ""), [*APPS, *extra], cutoff=0.65)
            if len(candidates) == 1:
                return f"Did you mean {candidates[0]}? Say ‘open {candidates[0]}’ to confirm."
            if candidates:
                choices = ", ".join(f"‘open {name}’" for name in candidates)
                return f"Which app did you mean? Say {choices}."
        return launcher(app)
    orig_command = command
    command = re.sub(r"\bc[. ]+p[. ]+u\b\.?", "cpu", command)
    command = re.sub(r"\br[. ]+a[. ]+m\b\.?", "ram", command)
    command = re.sub(r"^(?:show(?: me)?|what(?:['’]s| is)) ", "check ", command)
    command = re.sub(r"^check (?:my|the|system) ", "check ", command)
    if command in {"check cpu", "check cpu usage", "cpu usage"}:
        return f"CPU usage is {psutil.cpu_percent(interval=0.2):g}%."
    if command in {
        "check ram", "check ram usage", "ram usage",
        "check memory", "check memory usage", "memory usage",
        "check from usage", "check our am usage", "how much ram am i using", "how much memory am i using",
    }:
        memory = psutil.virtual_memory()
        return f"RAM usage is {memory.percent:g}% ({memory.used / 1024**3:.1f} GiB used)."
    if command in {"check disk", "check disk usage", "disk usage"}:
        disk = psutil.disk_usage("/")
        return f"Root disk usage is {disk.percent:g}% ({disk.free / 1024**3:.1f} GiB free)."
    if command in {"what time is it", "check time", "time", "tell me the time"}:
        now = datetime.now()
        time_format = preferences.time_format if preferences is not None else DEFAULT_TIME_FORMAT
        if time_format == 12:
            period = "AM" if now.hour < 12 else "PM"
            return f"It's {now.hour % 12 or 12}:{now.minute:02d} {period} local time."
        return now.strftime("It's %H:%M local time.")
    if command in {
        "what day is it", "what day is today", "what day is it today", "day of the week",
        "what is the date", "what is today's date", "what is the date today", "check date",
        "check today's date", "today's date", "date",
    }:
        now = datetime.now()
        return now.strftime("Today is %A, %B %d, %Y.")
    if command in {
        "check battery", "battery", "battery status", "check battery level",
        "check battery percentage", "how much battery do i have", "battery level",
    }:
        try:
            battery = psutil.sensors_battery()
        except (OSError, NotImplementedError):
            return "Battery status is unavailable."
        if battery is None:
            return "No battery detected (running on AC power or battery status unavailable)."
        percent = round(battery.percent)
        if battery.power_plugged is None:
            status = "status unknown"
        else:
            status = "charging" if battery.power_plugged else "on battery power"
        return f"Battery is at {percent}% ({status})."
    if command in {
        "check uptime", "uptime", "system uptime",
        "how long has the system been up", "how long has my computer been on",
    }:
        return _format_uptime(time.time() - psutil.boot_time())
    if command in {
        "check ip", "check ip address", "ip address", "what is my ip", "what is my ip address",
        "check network", "network status",
    }:
        return network_reply()
    if command in {
        "top processes", "check top processes", "check processes",
        "what is using the most memory", "what is using the most ram",
        "check using the most memory", "check using the most ram",
    }:
        return top_processes_reply()
    if command in {"check volume", "volume", "what is the volume", "get volume", "sound volume"}:
        info = pipewire_volume()
        if info is not None:
            vol, muted = info
            return f"Volume is {vol}% (muted)." if muted else f"Volume is {vol}%."
        return "Audio volume information is unavailable."
    if command in {"mute", "mute audio", "mute sound"}:
        return set_pipewire_mute(True)
    if command in {"unmute", "unmute audio", "unmute sound"}:
        return set_pipewire_mute(False)
    if match := re.fullmatch(r"(?:increase volume|volume up|turn up(?: the)? volume|louder)(?:\s+by\s+(\d{1,3})\s*(?:%|percent)?)?", command):
        step = max(1, min(100, int(match[1]))) if match[1] else 10
        return set_pipewire_volume(f"{step}%+")
    if match := re.fullmatch(r"(?:decrease volume|volume down|turn down(?: the)? volume|quieter|lower volume)(?:\s+by\s+(\d{1,3})\s*(?:%|percent)?)?", command):
        step = max(1, min(100, int(match[1]))) if match[1] else 10
        return set_pipewire_volume(f"{step}%-")
    if match := re.fullmatch(r"set (?:the )?volume (?:to )?(\d{1,3})\s*(?:%|percent)?", command):
        vol = max(0, min(100, int(match[1])))
        return set_pipewire_volume(f"{vol}%")
    if command in {"pause", "pause music", "pause media", "pause playback", "pause audio"}:
        return media_control("pause")
    if command in {"play", "resume music", "play music", "resume media", "resume playback"}:
        return media_control("play")
    if command in {"play pause", "toggle music", "toggle media", "toggle playback"}:
        return media_control("play_pause")
    if command in {"next track", "next song", "skip track", "skip song"}:
        return media_control("next")
    if command in {"previous track", "previous song", "last track", "go back a track"}:
        return media_control("previous")
    if command in {"what is playing", "what's playing", "whats playing", "check playing", "now playing", "media status"}:
        return media_control("status")
    if command in {"check brightness", "brightness", "what is the brightness", "screen brightness"}:
        return get_brightness()
    if match := re.fullmatch(r"(?:increase brightness|brightness up|brighter)(?:\s+by\s+(\d{1,3})\s*(?:%|percent)?)?", command):
        step = max(5, min(100, int(match[1]))) if match[1] else 10
        return adjust_brightness(step)
    if match := re.fullmatch(r"(?:decrease brightness|brightness down|dim(?: the)? screen|darker)(?:\s+by\s+(\d{1,3})\s*(?:%|percent)?)?", command):
        step = max(5, min(100, int(match[1]))) if match[1] else 10
        return adjust_brightness(-step)
    if match := re.fullmatch(r"set (?:the )?(?:screen )?brightness (?:to )?(\d{1,3})\s*(?:%|percent)?", command):
        return set_brightness(int(match[1]))
    if command in {"check wifi", "wifi status", "is wifi on"}:
        return wifi_control("status")
    if command in {"turn on wifi", "enable wifi", "wifi on"}:
        return wifi_control("on")
    if command in {"turn off wifi", "disable wifi", "wifi off"}:
        return wifi_control("off")
    if command in {"check bluetooth", "bluetooth status", "is bluetooth on"}:
        return bluetooth_control("status")
    if command in {"turn on bluetooth", "enable bluetooth", "bluetooth on"}:
        return bluetooth_control("on")
    if command in {"turn off bluetooth", "disable bluetooth", "bluetooth off"}:
        return bluetooth_control("off")
    if command in {"dark mode", "enable dark mode", "turn on dark mode", "switch to dark mode"}:
        return color_scheme_control("dark")
    if command in {"light mode", "enable light mode", "turn on light mode", "switch to light mode"}:
        return color_scheme_control("light")
    if command in {"toggle dark mode", "toggle theme", "switch theme"}:
        return color_scheme_control("toggle")
    if command in {"lock screen", "lock my screen", "lock computer", "lock my pc"}:
        return lock_screen()
    if command in {"check services", "service status", "services", "check local services"}:
        return check_services_reply()
    if command in {"take screenshot", "save screenshot", "screenshot", "capture screenshot"}:
        out_path = save_screenshot_file()
        return f"Saved screenshot to {out_path}."
    time_format = preferences.time_format if preferences is not None else DEFAULT_TIME_FORMAT
    if tz_answer := timezone_reply(orig_command, time_format=time_format):
        return tz_answer
    if conv_answer := convert_reply(orig_command):
        return conv_answer
    if date_answer := date_math_reply(orig_command):
        return date_answer
    if dev_answer := devtools_reply(orig_command):
        return dev_answer
    if math_answer := safe_math_reply(orig_command):
        return math_answer
    return None
