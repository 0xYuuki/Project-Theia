import os
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

from theia.errors import AssistantError
from theia.vision import capture_screen_png


def _clean_env():
    return {key: value for key, value in os.environ.items() if key != "OPENAI_API_KEY"}


def _list_mpris_players():
    busctl = shutil.which("busctl")
    if busctl:
        try:
            res = subprocess.run(
                [busctl, "--user", "list", "--no-legend"],
                capture_output=True, text=True, check=True, timeout=2, env=_clean_env(),
            )
            players = []
            for line in res.stdout.splitlines():
                name = line.split(None, 1)[0] if line.strip() else ""
                if name.startswith("org.mpris.MediaPlayer2."):
                    players.append(name)
            return players
        except (OSError, subprocess.SubprocessError):
            pass
    return []


def media_control(action):
    playerctl = shutil.which("playerctl")
    if playerctl:
        cmd_map = {
            "play": ["play"],
            "pause": ["pause"],
            "play_pause": ["play-pause"],
            "next": ["next"],
            "previous": ["previous"],
            "status": ["metadata", "--format", "{{status}}: {{title}} - {{artist}}"],
        }
        args = cmd_map.get(action)
        if args:
            try:
                res = subprocess.run(
                    [playerctl, *args],
                    capture_output=True, text=True, check=True, timeout=2, env=_clean_env(),
                )
                if action == "status":
                    out = res.stdout.strip()
                    return f"Media {out}." if out else "No active media player."
                return {
                    "play": "Media playing.",
                    "pause": "Media paused.",
                    "play_pause": "Toggled media playback.",
                    "next": "Skipped to next track.",
                    "previous": "Returned to previous track.",
                }[action]
            except (OSError, subprocess.SubprocessError):
                return "No active media player found."

    gdbus = shutil.which("gdbus")
    players = _list_mpris_players()
    if not gdbus or not players:
        return "No active media player found."
    target = players[0]

    if action == "status":
        try:
            status_res = subprocess.run(
                [
                    gdbus, "call", "--session", "--dest", target,
                    "--object-path", "/org/mpris/MediaPlayer2",
                    "--method", "org.freedesktop.DBus.Properties.Get",
                    "org.mpris.MediaPlayer2.Player", "PlaybackStatus",
                ],
                capture_output=True, text=True, check=True, timeout=2, env=_clean_env(),
            )
            meta_res = subprocess.run(
                [
                    gdbus, "call", "--session", "--dest", target,
                    "--object-path", "/org/mpris/MediaPlayer2",
                    "--method", "org.freedesktop.DBus.Properties.Get",
                    "org.mpris.MediaPlayer2.Player", "Metadata",
                ],
                capture_output=True, text=True, check=True, timeout=2, env=_clean_env(),
            )
            status_match = re.search(r"'([^']+)'", status_res.stdout)
            status = status_match[1] if status_match else "Active"
            title_match = re.search(r"'xesam:title':\s*<'([^']+)'>", meta_res.stdout)
            title = title_match[1] if title_match else ""
            return f"{status}: {title}." if title else f"Media status: {status}."
        except (OSError, subprocess.SubprocessError):
            return "Couldn't read media status."

    method_map = {
        "play": "Play",
        "pause": "Pause",
        "play_pause": "PlayPause",
        "next": "Next",
        "previous": "Previous",
    }
    method = method_map.get(action)
    if not method:
        return "Unsupported media action."
    try:
        subprocess.run(
            [
                gdbus, "call", "--session", "--dest", target,
                "--object-path", "/org/mpris/MediaPlayer2",
                "--method", f"org.mpris.MediaPlayer2.Player.{method}",
            ],
            check=True, timeout=2, env=_clean_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        return {
            "play": "Media playing.",
            "pause": "Media paused.",
            "play_pause": "Toggled media playback.",
            "next": "Skipped to next track.",
            "previous": "Returned to previous track.",
        }[action]
    except (OSError, subprocess.SubprocessError):
        return "Couldn't control the media player."


def _kde_brightness(gdbus, percent=None):
    base = [
        gdbus, "call", "--session", "--dest", "org.kde.Solid.PowerManagement",
        "--object-path", "/org/kde/Solid/PowerManagement/Actions/BrightnessControl",
    ]
    if percent is None:
        cur = subprocess.run(
            [*base, "--method", "org.kde.Solid.PowerManagement.Actions.BrightnessControl.brightness"],
            capture_output=True, text=True, check=True, timeout=2, env=_clean_env(),
        )
        mx = subprocess.run(
            [*base, "--method", "org.kde.Solid.PowerManagement.Actions.BrightnessControl.brightnessMax"],
            capture_output=True, text=True, check=True, timeout=2, env=_clean_env(),
        )
        c_val = int(re.search(r"(\d+)", cur.stdout)[1])
        m_val = int(re.search(r"(\d+)", mx.stdout)[1])
        return round(c_val * 100 / m_val) if m_val > 0 else None
    mx = subprocess.run(
        [*base, "--method", "org.kde.Solid.PowerManagement.Actions.BrightnessControl.brightnessMax"],
        capture_output=True, text=True, check=True, timeout=2, env=_clean_env(),
    )
    m_val = int(re.search(r"(\d+)", mx.stdout)[1])
    target = max(1, min(m_val, round(m_val * percent / 100)))
    subprocess.run(
        [*base, "--method", "org.kde.Solid.PowerManagement.Actions.BrightnessControl.setBrightness", str(target)],
        check=True, timeout=2, env=_clean_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    return round(target * 100 / m_val)


def get_brightness():
    bctl = shutil.which("brightnessctl")
    if bctl:
        try:
            cur = int(subprocess.run([bctl, "get"], capture_output=True, text=True, check=True, timeout=2, env=_clean_env()).stdout.strip())
            mx = int(subprocess.run([bctl, "max"], capture_output=True, text=True, check=True, timeout=2, env=_clean_env()).stdout.strip())
            if mx > 0:
                return f"Screen brightness is {round(cur * 100 / mx)}%."
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
    gdbus = shutil.which("gdbus")
    if gdbus:
        try:
            pct = _kde_brightness(gdbus)
            if pct is not None:
                return f"Screen brightness is {pct}%."
        except (OSError, subprocess.SubprocessError, ValueError, TypeError):
            pass
    return "Screen brightness control is unavailable."


def set_brightness(percent):
    percent = max(5, min(100, int(percent)))
    bctl = shutil.which("brightnessctl")
    if bctl:
        try:
            subprocess.run(
                [bctl, "set", f"{percent}%"],
                check=True, timeout=2, env=_clean_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            return f"Screen brightness set to {percent}%."
        except (OSError, subprocess.SubprocessError):
            pass
    gdbus = shutil.which("gdbus")
    if gdbus:
        try:
            pct = _kde_brightness(gdbus, percent)
            return f"Screen brightness set to {pct}%."
        except (OSError, subprocess.SubprocessError, ValueError, TypeError):
            pass
    return "Screen brightness control is unavailable."


def adjust_brightness(delta):
    bctl = shutil.which("brightnessctl")
    if bctl:
        arg = f"{abs(delta)}%+" if delta >= 0 else f"{abs(delta)}%-"
        try:
            subprocess.run(
                [bctl, "set", arg],
                check=True, timeout=2, env=_clean_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            return get_brightness()
        except (OSError, subprocess.SubprocessError):
            pass
    gdbus = shutil.which("gdbus")
    if gdbus:
        try:
            cur = _kde_brightness(gdbus)
            if cur is not None:
                pct = _kde_brightness(gdbus, max(5, min(100, cur + delta)))
                return f"Screen brightness set to {pct}%."
        except (OSError, subprocess.SubprocessError, ValueError, TypeError):
            pass
    return "Screen brightness control is unavailable."


def wifi_control(action):
    """Inspect or toggle Wi-Fi radio via nmcli."""
    nmcli = shutil.which("nmcli")
    if not nmcli:
        return "Wi-Fi control requires NetworkManager (nmcli)."
    try:
        if action == "status":
            res = subprocess.run(
                [nmcli, "radio", "wifi"],
                capture_output=True, text=True, check=True, timeout=3, env=_clean_env(),
            )
            state = res.stdout.strip().casefold()
            return f"Wi-Fi is {'enabled' if state == 'enabled' else state or 'unknown'}."
        if action in {"on", "off"}:
            subprocess.run(
                [nmcli, "radio", "wifi", action],
                check=True, timeout=4, env=_clean_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            return f"Wi-Fi turned {action}."
    except (OSError, subprocess.SubprocessError):
        return "Couldn't change Wi-Fi state."
    return "Unsupported Wi-Fi action."


def bluetooth_control(action):
    """Inspect or toggle Bluetooth power via bluetoothctl."""
    bt = shutil.which("bluetoothctl")
    if not bt:
        return "Bluetooth control requires bluetoothctl."
    try:
        if action == "status":
            res = subprocess.run(
                [bt, "show"],
                capture_output=True, text=True, check=True, timeout=3, env=_clean_env(),
            )
            powered = re.search(r"Powered:\s*(yes|no)", res.stdout, re.IGNORECASE)
            if powered:
                return "Bluetooth is on." if powered[1].casefold() == "yes" else "Bluetooth is off."
            return "Bluetooth status is unknown."
        if action in {"on", "off"}:
            subprocess.run(
                [bt, "power", action],
                check=True, timeout=4, env=_clean_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            return f"Bluetooth turned {action}."
    except (OSError, subprocess.SubprocessError):
        return "Couldn't change Bluetooth state."
    return "Unsupported Bluetooth action."


def color_scheme_control(mode):
    """Get, toggle, or set GNOME light/dark appearance via gsettings."""
    gsettings = shutil.which("gsettings")
    if not gsettings:
        return "Appearance theme control requires gsettings (GNOME)."
    schema = "org.gnome.desktop.interface"
    key = "color-scheme"
    try:
        if mode == "toggle":
            cur = subprocess.run(
                [gsettings, "get", schema, key],
                capture_output=True, text=True, check=True, timeout=2, env=_clean_env(),
            )
            mode = "light" if "prefer-dark" in cur.stdout else "dark"
        target = "prefer-dark" if mode == "dark" else "default"
        subprocess.run(
            [gsettings, "set", schema, key, target],
            check=True, timeout=2, env=_clean_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        return "Switched desktop to dark mode." if mode == "dark" else "Switched desktop to light mode."
    except (OSError, subprocess.SubprocessError):
        return "Couldn't change desktop color scheme."


def lock_screen():
    """Lock the current desktop session safely."""
    loginctl = shutil.which("loginctl")
    if loginctl:
        try:
            subprocess.run(
                [loginctl, "lock-session"],
                check=True, timeout=3, env=_clean_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            return "Screen locked."
        except (OSError, subprocess.SubprocessError):
            pass
    screensaver = shutil.which("xdg-screensaver")
    if screensaver:
        try:
            subprocess.run(
                [screensaver, "lock"],
                check=True, timeout=3, env=_clean_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            return "Screen locked."
        except (OSError, subprocess.SubprocessError):
            pass
    return "Screen lock tool is unavailable."


def power_action(action):
    """Execute a confirmed systemd power action (suspend, reboot, poweroff)."""
    if action not in {"suspend", "reboot", "poweroff"}:
        return "Unsupported power action."
    systemctl = shutil.which("systemctl")
    if not systemctl:
        return "systemctl is unavailable."
    try:
        subprocess.Popen(
            [systemctl, action],
            env=_clean_env(), start_new_session=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except OSError:
        return f"Could not execute {action}."
    return {
        "suspend": "Putting system to sleep.",
        "reboot": "Restarting system.",
        "poweroff": "Shutting down system.",
    }[action]


def check_services_reply():
    """Check active status of safe, fixed user/desktop services via systemctl."""
    systemctl = shutil.which("systemctl")
    if not systemctl:
        return "Service status check requires systemctl."
    units = (
        ("ollama", "user_or_system"),
        ("pipewire", "user"),
        ("wireplumber", "user"),
        ("xdg-desktop-portal", "user"),
    )
    statuses = []
    for unit, scope in units:
        state = "inactive"
        args = [systemctl, "--user", "is-active", unit]
        try:
            res = subprocess.run(
                args, capture_output=True, text=True, timeout=2, env=_clean_env(),
            )
            state = res.stdout.strip() or ("active" if res.returncode == 0 else "inactive")
        except (OSError, subprocess.SubprocessError):
            state = "unknown"
        if state != "active" and scope == "user_or_system":
            try:
                sys_res = subprocess.run(
                    [systemctl, "is-active", unit],
                    capture_output=True, text=True, timeout=2, env=_clean_env(),
                )
                if sys_res.returncode == 0:
                    state = sys_res.stdout.strip() or "active"
            except (OSError, subprocess.SubprocessError):
                pass
        statuses.append(f"{unit}: {state}")
    return "Service status: " + ", ".join(statuses) + "."


def save_screenshot_file(directory=None):
    """Capture screen PNG using existing desktop helpers and save under ~/Pictures/Theia."""
    png_bytes = capture_screen_png()
    target_dir = Path(directory) if directory is not None else Path.home() / "Pictures" / "Theia"
    try:
        target_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        out_path = target_dir / f"screenshot-{datetime.now():%Y%m%d-%H%M%S}.png"
        out_path.write_bytes(png_bytes)
    except OSError as error:
        raise AssistantError(f"Couldn't save screenshot to {target_dir}.") from error
    return out_path
