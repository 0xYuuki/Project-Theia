import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import main as main_module
from theia.assistant import Assistant, Reply
from theia.audio import available_voices
from theia.bookmarks import Bookmarks
from theia.clipboard import ClipboardRing
from theia.commands import local_reply
from theia.conversions import convert_reply, timezone_reply
from theia.dialogs import SettingsDialog
from theia.errors import AssistantError
from theia.focus import FocusLog
from theia.ipc import TriggerServer, send_trigger
from theia.knowledge import KnowledgeBase
from theia.preferences import Preferences
from theia.tone import tone_for_message
from theia.ui import Window, style_application


class ProFeaturesUnitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmp_path = Path(self.tmp.name)

    def make_assistant(self, *, ollama=None):
        env = {"XDG_CONFIG_HOME": self.tmp.name, "XDG_DATA_HOME": self.tmp.name}
        with patch.dict(os.environ, env, clear=True), patch(
            "theia.assistant.dotenv_values",
            return_value={"THEIA_CHAT_BACKEND": "ollama" if ollama is not None else "openai", "THEIA_VOICE_BACKEND": "openai"},
        ):
            assistant = Assistant()
        if ollama is not None:
            assistant.ollama = ollama
        return assistant

    # 1. OS-wide trigger IPC & CLI flags
    def test_trigger_server_and_cli_flags(self):
        app = QApplication.instance() or QApplication([])
        sock_path = self.tmp_path / "trigger.sock"
        received = []
        server = TriggerServer(path=sock_path)
        server.triggered.connect(received.append)
        server.start()
        self.addCleanup(server.stop)

        self.assertTrue(send_trigger("toggle-record", path=sock_path))
        self.assertTrue(send_trigger("hands-free", path=sock_path))
        self.assertTrue(send_trigger("show", path=sock_path))
        self.assertFalse(send_trigger("invalid-cmd", path=sock_path))

        for _ in range(30):
            app.processEvents()
            if len(received) == 3:
                break
            QTest.qWait(10)
        self.assertEqual(received, ["toggle-record", "hands-free", "show"])

        with patch("main.send_trigger", return_value=True) as send_mock, patch("main.run") as run_mock:
            self.assertEqual(main_module.main(["--trigger"]), 0)
            send_mock.assert_called_once_with("toggle-record")
            run_mock.assert_not_called()

        with patch("main.send_trigger", side_effect=[False]) as send_mock, patch("main.run", return_value=0) as run_mock:
            self.assertEqual(main_module.main(["--hands-free"]), 0)
            send_mock.assert_called_once_with("hands-free")
            run_mock.assert_called_once()

    # 2. Custom app & URL bookmarks
    def test_bookmarks_validation_and_assistant_commands(self):
        bm = Bookmarks(self.tmp_path / "bookmarks.json")
        key, target = bm.add("Work Docs", "https://docs.python.org")
        self.assertEqual((key, target), ("work docs", "https://docs.python.org"))
        self.assertEqual(bm.list()["work docs"]["kind"], "url")

        with self.assertRaises(AssistantError):
            bm.add("bad", "code; rm -rf /")
        with self.assertRaises(AssistantError):
            bm.add("badfile", "file:///etc/passwd")

        with patch("shutil.which", return_value="/usr/bin/xdg-open"), patch("subprocess.Popen") as popen:
            reply = local_reply("open work docs", bookmarks=bm)
        self.assertIn("Launch requested for work docs", reply)
        popen.assert_called_once()

        assistant = self.make_assistant()
        self.assertIn("Bookmarked", assistant.prepare_reply("Bookmark notes app as gedit").text)
        self.assertIn("gedit", assistant.prepare_reply("List bookmarks").text)
        self.assertIn("Removed bookmark", assistant.prepare_reply("Remove bookmark notes app").text)

    # 3. Offline timezones & unit conversions
    def test_timezone_and_unit_conversions(self):
        tz24 = timezone_reply("What time is it in Tokyo?", time_format=24)
        self.assertIsNotNone(tz24)
        self.assertIn("Tokyo", tz24)

        tz12 = timezone_reply("check time in UTC", time_format=12)
        self.assertIsNotNone(tz12)
        self.assertRegex(tz12, r"(AM|PM)")

        self.assertEqual(convert_reply("Convert 5 km to miles"), "5 km is 3.1069 mi.")
        self.assertEqual(convert_reply("100 C to F"), "100 °C is 212 °F.")
        self.assertEqual(convert_reply("Convert 2.5 kg to lbs"), "2.5 kg is 5.5116 lb.")
        self.assertEqual(convert_reply("What's 2 GB in MB?"), "2 GB is 2048 MB.")
        self.assertIsNone(convert_reply("5 km to kg"))

        # Check routing through local_reply even after "what is" normalization
        self.assertIn("32 °F is 0 °C.", local_reply("what is 32 F in C"))
        self.assertIn("London", local_reply("what is the time in London"))

    # 4. Piper multi-voice selector
    def test_piper_multi_voice_selector(self):
        voices_dir = self.tmp_path / "voices"
        voices_dir.mkdir()
        (voices_dir / "en_US-kristin-medium.onnx").write_bytes(b"v1")
        (voices_dir / "en_GB-alba-medium.onnx").write_bytes(b"v2")
        (voices_dir / "incomplete.onnx").unlink(missing_ok=True)
        # Missing JSON sidecar shouldn't appear
        (voices_dir / "missing_json.onnx").write_bytes(b"bad")
        (voices_dir / "en_US-kristin-medium.onnx.json").write_text("{}")
        (voices_dir / "en_GB-alba-medium.onnx.json").write_text("{}")
        self.assertEqual(
            available_voices(voices_dir),
            ["en_GB-alba-medium", "en_US-kristin-medium"],
        )

        assistant = self.make_assistant()
        with patch("theia.assistant.available_voices", return_value=["en_GB-alba-medium", "en_US-kristin-medium"]):
            listed = assistant.prepare_reply("List voices")
            self.assertIn("en_GB-alba-medium", listed.text)
            switched = assistant.prepare_reply("Switch voice to alba")
            self.assertIn("en_GB-alba-medium", switched.text)
        self.assertEqual(assistant.voice_model_name(), "en_GB-alba-medium")

    # 5. Local folder SQLite FTS5 knowledge base
    def test_knowledge_base_index_search_and_ask(self):
        docs_dir = self.tmp_path / "notes_dir"
        docs_dir.mkdir()
        (docs_dir / "architecture.md").write_text("Project Theia uses SQLite FTS5 for local folder indexing.", encoding="utf-8")
        (docs_dir / ".hidden.txt").write_text("secret ignored", encoding="utf-8")

        fake_ollama = Mock()
        fake_ollama.reply.return_value = "Theia uses SQLite FTS5 [architecture.md, lines 1-1]."
        assistant = self.make_assistant(ollama=fake_ollama)

        idx_reply = assistant.prepare_reply(f"Index folder {docs_dir}")
        self.assertIn("Indexed 1 files", idx_reply.text)

        search_reply = assistant.prepare_reply("Search docs for FTS5")
        self.assertIn("architecture.md", search_reply.text)
        self.assertIn("FTS5", search_reply.text)

        ask_reply = assistant.prepare_reply("Ask my docs what Theia uses for indexing")
        self.assertIn("SQLite FTS5", ask_reply.text)
        self.assertIn("Sources", ask_reply.text)
        fake_ollama.reply.assert_called_once()

    # 6. Opt-in clipboard history ring
    def test_clipboard_ring_opt_in_and_explain(self):
        ring = ClipboardRing(maxlen=5)
        ring.push("alpha")
        ring.push("alpha")  # consecutive duplicate skipped
        ring.push("beta")
        self.assertEqual(ring.items(), ["beta", "alpha"])
        self.assertEqual(ring.get(2), "alpha")
        self.assertIsNone(ring.get(99))

        fake_ollama = Mock()
        fake_ollama.reply.return_value = "Alpha explanation."
        assistant = self.make_assistant(ollama=fake_ollama)
        off_reply = assistant.prepare_reply("Show clipboard history")
        self.assertIn("Clipboard history is off", off_reply.text)

        assistant.preferences.set("clipboard_history", True)
        assistant.clipboard_ring.push("first copy")
        assistant.clipboard_ring.push("second copy")
        hist = assistant.prepare_reply("Show clipboard history")
        self.assertIn("second copy", hist.text)
        self.assertIn("first copy", hist.text)

        explained = assistant.prepare_reply("Explain clipboard item 2")
        self.assertEqual(explained.text, "Alpha explanation.")
        fake_ollama.reply.assert_called_once()

    # 7. Single-step Undo
    def test_single_step_undo_memory_note_reminder(self):
        assistant = self.make_assistant()

        assistant.prepare_reply("Remember that my favorite editor is Vim")
        self.assertTrue(any("Vim" in item.fact for item in assistant.memory.list()))
        undo_mem = assistant.prepare_reply("Undo")
        self.assertIn("Undid", undo_mem.text)
        self.assertFalse(any("Vim" in item.fact for item in assistant.memory.list()))

        assistant.prepare_reply("Take a note: call Alice tomorrow")
        self.assertEqual(len(assistant.notes.list()), 1)
        undo_note = assistant.prepare_reply("Undo")
        self.assertIn("Undid", undo_note.text)
        self.assertEqual(len(assistant.notes.list()), 0)

        with patch("theia.assistant.set_pipewire_mute"), patch("theia.assistant.media_control"):
            assistant.prepare_reply("Start pomodoro for 10 minutes")
        self.assertEqual(len(assistant.reminders.pending()), 1)
        undo_rem = assistant.prepare_reply("Undo")
        self.assertIn("Undid", undo_rem.text)
        self.assertEqual(len(assistant.reminders.pending()), 0)

        nothing = assistant.prepare_reply("Undo")
        self.assertIn("Nothing recent to undo", nothing.text)

    # 8. Pomodoro & FocusLog
    def test_pomodoro_and_focus_stats(self):
        assistant = self.make_assistant()
        with patch("theia.assistant.set_pipewire_mute") as mute, patch("theia.assistant.media_control") as media:
            pomo = assistant.prepare_reply("Start pomodoro for 25 minutes")
        self.assertIn("Pomodoro (25 min) started", pomo.text)
        mute.assert_called_once_with(True)
        media.assert_called_once_with("pause")

        brk = assistant.prepare_reply("Take a break")
        self.assertIn("5-minute break started", brk.text)

        stats = assistant.prepare_reply("Focus stats")
        self.assertIn("1 focus session", stats.text)
        self.assertIn("25 minutes total", stats.text)

        log = FocusLog(self.tmp_path / "focus.sqlite3")
        log.record(15, now=1_700_000_000)
        log.record(25, now=1_700_000_100)
        self.assertEqual(log.today_summary(now=1_700_000_200), (2, 40))

    # 9. Settings dialog new controls & Window proactive alerts / clipboard / trigger
    def test_settings_and_window_alerts_and_clipboard(self):
        app = QApplication.instance() or QApplication([])
        style_application(app)
        prefs = Preferences(self.tmp_path / "prefs.json")

        with patch("theia.dialogs.available_voices", return_value=["en_US-kristin-medium", "en_GB-alba-medium"]):
            dlg = SettingsDialog(prefs, None)
        self.assertIn("voice_model", dlg.fields)
        self.assertEqual(dlg.fields["voice_model"].findData("en_GB-alba-medium") >= 0, True)
        dlg.deleteLater()

        assistant = SimpleNamespace(
            chat_status="Local commands",
            prepare_reply=Mock(return_value=Reply("ok", "ok")),
            reminders=SimpleNamespace(take_due=lambda: []),
            speaking_pace=lambda text: tone_for_message(text).length_scale,
            transcribe=Mock(return_value="check RAM"),
            whisper=None,
            interruption=SimpleNamespace(route=None),
            voice_backend="whisper",
            voice_unavailable_reason="Mic offline",
            preferences=prefs,
            clipboard_ring=ClipboardRing(maxlen=5),
            voice_model_name=lambda: None,
        )
        window = Window(assistant)
        self.addCleanup(window.close)
        window.show()

        # Test clipboard history opt-in recording
        prefs.set("clipboard_history", False)
        QApplication.clipboard().setText("ignored secret")
        window.record_clipboard_change()
        self.assertEqual(assistant.clipboard_ring.items(), [])

        prefs.set("clipboard_history", True)
        QApplication.clipboard().setText("captured snippet")
        window.record_clipboard_change()
        self.assertEqual(assistant.clipboard_ring.items(), ["captured snippet"])

        # Test proactive low battery + high disk alerts with cooldown
        prefs.set("system_alerts", True)
        low_batt = SimpleNamespace(percent=10.0, power_plugged=False)
        with patch("theia.ui.system_usage", return_value=(12.0, 40.0, 95.0)), patch(
            "theia.ui.psutil.sensors_battery", return_value=low_batt
        ), patch("theia.ui.send_notification") as notify, patch("theia.ui.time.monotonic", return_value=100.0):
            window.update_metrics()
            self.assertEqual(notify.call_count, 2)
            # Second tick within 30-min cooldown does not re-notify
            window.update_metrics()
            self.assertEqual(notify.call_count, 2)
        self.assertIn("Disk space is getting low", window.transcript.toPlainText())
        self.assertIn("Battery is low", window.transcript.toPlainText())


if __name__ == "__main__":
    unittest.main()
