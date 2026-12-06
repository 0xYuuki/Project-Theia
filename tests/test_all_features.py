import json
import os
import sqlite3
import unittest
import wave
from contextlib import closing
from datetime import datetime
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from theia.appearance import VoiceOrb
from theia.assistant import Assistant
from theia.audio import frame_level, render_chime, speak_stream
from theia.desktop import adjust_brightness, get_brightness, media_control, set_brightness
from theia.errors import AssistantError
from theia.ollama import OllamaChat
from theia.preferences import Preferences
from theia.reminders import Reminders, reminder_reply
from theia.routines import Routines
from theia.ui import Window, style_application
from theia.vision import explain_screen, vision_ollama_reply
from theia.web import weather_reply, web_search_reply


class AllNewFeaturesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        style_application(cls.app)

    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.config_dir = Path(self.directory.name)
        self.preferences = Preferences(self.config_dir / "preferences.json")
        with patch.dict(os.environ, {}, clear=True), patch(
            "theia.assistant.dotenv_values", return_value={"THEIA_CHAT_BACKEND": "ollama"},
        ):
            self.assistant = Assistant(preferences=self.preferences)
        self.assistant.ollama = Mock()

    def test_chimes_and_reactive_voice_orb(self):
        for kind in ("wake", "done", "error"):
            wav = render_chime(kind)
            with wave.open(BytesIO(wav), "rb") as audio:
                self.assertGreater(audio.getnframes(), 100)

        self.assertEqual(frame_level(b""), 0.0)
        self.assertGreater(frame_level(b"\x00\x20" * 320), 0.5)

        orb = VoiceOrb()
        orb.set_level(0.8)
        self.assertAlmostEqual(orb.level, 0.8)
        orb.active = True
        orb.grab()
        orb.advance()
        self.assertLess(orb.level, 0.8)
        orb.deleteLater()

    def test_streaming_ollama_and_pipelined_speech(self):
        lines = [
            json.dumps({"message": {"content": "<thi"}, "done": False}).encode() + b"\n",
            json.dumps({"message": {"content": "nk>hidden</think>Hello "}, "done": False}).encode() + b"\n",
            json.dumps({"message": {"content": "world. Next sentence!"}, "done": True}).encode() + b"\n",
        ]
        response = MagicMock(status=200)
        response.__enter__.return_value = response
        response.__iter__.return_value = iter(lines)
        with patch("theia.ollama.HTTPConnection") as connect:
            connect.return_value.getresponse.return_value = response
            chunks = list(OllamaChat().stream_reply([{"role": "user", "content": "Hi"}]))
        self.assertEqual("".join(chunks), "Hello world. Next sentence!")

        spoken_sentences = []
        with (
            patch("theia.audio.render_speech", side_effect=lambda s, **_: (spoken_sentences.append(s), b"wav")[1]),
            patch("theia.audio.play_audio") as play,
        ):
            speak_stream(iter(["Hello ", "world. ", "How are you?"]))
        self.assertEqual(spoken_sentences, ["Hello world.", "How are you?"])
        self.assertEqual(play.call_count, 2)

        # Assistant streaming integration
        self.preferences.set("streaming_speech", True)
        self.assistant.ollama.stream_reply.return_value = iter(["First line. ", "Second line."])
        streamed = []
        reply = self.assistant.prepare_reply(
            "Tell me something",
            spoken=True,
            stream_speech=lambda it: streamed.extend(list(it)),
        )
        self.assertEqual(reply.text, "First line. Second line.")
        self.assertEqual(reply.action, "streamed")
        self.assertEqual("".join(streamed), "First line. Second line.")

    def test_mpris_media_and_brightness_controls(self):
        with (
            patch("theia.desktop.shutil.which", side_effect=lambda name: "/usr/bin/playerctl" if name == "playerctl" else None),
            patch("theia.desktop.subprocess.run") as run,
        ):
            run.return_value = SimpleNamespace(stdout="Playing: Song - Artist\n", returncode=0)
            self.assertEqual(self.assistant.reply("What's playing?"), "Media Playing: Song - Artist.")
            self.assertEqual(self.assistant.reply("Pause music"), "Media paused.")
            self.assertEqual(self.assistant.reply("Next track"), "Skipped to next track.")

        with (
            patch("theia.desktop.shutil.which", side_effect=lambda name: "/usr/bin/brightnessctl" if name == "brightnessctl" else None),
            patch("theia.desktop.subprocess.run") as run,
        ):
            run.side_effect = [
                SimpleNamespace(stdout="500\n"),
                SimpleNamespace(stdout="1000\n"),
                SimpleNamespace(returncode=0),
                SimpleNamespace(returncode=0),
                SimpleNamespace(stdout="400\n"),
                SimpleNamespace(stdout="1000\n"),
            ]
            self.assertEqual(self.assistant.reply("Check brightness"), "Screen brightness is 50%.")
            self.assertEqual(self.assistant.reply("Set brightness to 70%"), "Screen brightness set to 70%.")
            self.assertEqual(self.assistant.reply("Dim the screen"), "Screen brightness is 40%.")

    def test_focus_mode_and_daily_briefing(self):
        self.assistant.notes.add("Review PR")
        self.assistant.reminders.add(datetime(2026, 12, 6, 18, 0).timestamp(), "Dinner")
        with patch("theia.commands.psutil.sensors_battery", return_value=SimpleNamespace(percent=90, power_plugged=True)):
            brief = self.assistant.reply("Daily briefing")
        self.assertIn("Review PR", brief)
        self.assertIn("Dinner", brief)
        self.assertIn("90%", brief)

        with patch("theia.assistant.set_pipewire_mute") as mute, patch("theia.assistant.media_control") as media:
            reply = self.assistant.reply("Focus mode for 20 minutes")
        mute.assert_called_once_with(True)
        media.assert_called_once_with("pause")
        self.assertIn("Focus mode started", reply)
        self.assertTrue(any("Focus session finished" in r.label for r in self.assistant.reminders.pending()))

    def test_recurring_reminders_migration_and_snooze(self):
        # Create legacy 3-column reminders DB to test auto-migration
        legacy_path = self.config_dir / "legacy.sqlite3"
        with closing(sqlite3.connect(legacy_path)) as db, db:
            db.execute("CREATE TABLE reminders(id INTEGER PRIMARY KEY AUTOINCREMENT, due REAL NOT NULL, label TEXT NOT NULL)")
            db.execute("INSERT INTO reminders(due, label) VALUES (100.0, 'Legacy task')")
        migrated = Reminders(legacy_path)
        due_items = migrated.take_due(now=200.0)
        self.assertEqual([i.label for i in due_items], ["Legacy task"])
        snooze_res = migrated.snooze_last(5, now=200.0)
        self.assertEqual(snooze_res.due, 500.0)

        # Recurring weekday reminder
        friday_morning = datetime(2026, 12, 4, 8, 0).timestamp()  # Friday
        store = self.assistant.reminders
        reply = reminder_reply("Remind me every weekday at 9 AM to check email", store, 24, now=friday_morning)
        self.assertIn("every weekday", reply)
        pending = store.pending()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0].recurrence, "weekdays")

        # Trigger Friday 9:00 AM -> should auto-schedule Monday 9:00 AM!
        friday_905 = datetime(2026, 12, 4, 9, 5).timestamp()
        fired = store.take_due(now=friday_905)
        self.assertEqual(len(fired), 1)
        next_pending = store.pending()
        self.assertEqual(len(next_pending), 1)
        self.assertEqual(datetime.fromtimestamp(next_pending[0].due).weekday(), 0)  # Monday

        # Snooze via assistant command
        snoozed_reply = self.assistant.reply("Snooze for 15 minutes")
        self.assertIn("Snoozed check email", snoozed_reply)

    def test_routines_crud_and_execution(self):
        r = self.assistant.reply("Create routine morning check: check memory, then what day is it")
        self.assertIn("morning check", r)
        self.assertIn("2 steps", r)
        self.assertIn("morning check", self.assistant.reply("List routines"))

        out = self.assistant.reply("Morning check")
        self.assertIn("RAM usage", out)
        self.assertIn("Today is", out)

        self.assertIn("Deleted routine", self.assistant.reply("Delete routine morning check"))
        self.assertEqual(self.assistant.routines.list(), [])

    def test_screen_qa_ocr_and_vision(self):
        with (
            patch("theia.vision.capture_screen_png", return_value=b"png"),
            patch("theia.vision.ocr_image_bytes", return_value="SyntaxError: invalid syntax"),
        ):
            self.assistant.ollama.reply.return_value = "There is a Python syntax error on screen."
            reply = self.assistant.reply("Explain my screen")
        self.assertIn("syntax error", reply)

        resp = MagicMock(status=200)
        resp.__enter__.return_value = resp
        resp.read.return_value = json.dumps({"message": {"content": "A terminal window."}}).encode()
        with patch("theia.vision.HTTPConnection") as connect:
            connect.return_value.getresponse.return_value = resp
            res = vision_ollama_reply("llava", b"png")
        self.assertEqual(res, "A terminal window.")

    def test_opt_in_weather_and_web_lookup(self):
        self.assertIn("Online skills are off", self.assistant.reply("What's the weather in Tokyo?"))
        self.assertIn("Online skills are off", self.assistant.reply("Search the web for Fedora Linux"))

        self.assertIn("enabled", self.assistant.reply("Enable online skills"))
        with patch("theia.web._fetch_json") as fetch:
            fetch.side_effect = [
                {"results": [{"name": "Tokyo", "country": "Japan", "latitude": 35.6, "longitude": 139.6}]},
                {"current": {"temperature_2m": 16, "apparent_temperature": 15, "weather_code": 1, "wind_speed_10m": 8}},
            ]
            w = self.assistant.reply("What's the weather in Tokyo?")
            self.assertIn("Tokyo, Japan", w)
            self.assertIn("16°C", w)

        with patch("theia.web._fetch_json", return_value={"AbstractText": "Fedora is a Linux distribution."}):
            s = self.assistant.reply("Search the web for Fedora Linux")
            self.assertIn("Fedora is a Linux distribution", s)

    def test_minimize_to_tray_behavior(self):
        self.preferences.set("minimize_to_tray", True)
        window = Window(self.assistant)
        self.addCleanup(window.quit_from_tray)
        fake_tray = MagicMock()
        fake_tray.isVisible.return_value = True
        window.tray = fake_tray
        window.show()
        window.close()
        # With minimize_to_tray=True, window hides instead of closing
        self.assertFalse(window.isVisible())
        self.assertFalse(window.closing)
        window.quit_from_tray()
