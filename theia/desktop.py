import os
import re
import shutil
import subprocess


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
