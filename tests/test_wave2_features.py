import os
import unittest
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from theia.assistant import Assistant, Reply
from theia.clipboard import clean_clipboard_url, clipboard_stats_reply, format_clipboard_json
from theia.commands import local_reply
from theia.conversions import date_math_reply
from theia.dialogs import CommandPaletteDialog
from theia.errors import AssistantError
from theia.preferences import Preferences
from theia.todos import TodoList
from theia.tone import tone_for_message
from theia.ui import Window, style_application


class Wave2FeaturesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmp_path = Path(self.tmp.name)

    def make_assistant(self):
        env = {"XDG_CONFIG_HOME": self.tmp.name, "XDG_DATA_HOME": self.tmp.name}
        with patch.dict(os.environ, env, clear=True), patch(
            "theia.assistant.dotenv_values",
            return_value={"THEIA_CHAT_BACKEND": "off", "THEIA_VOICE_BACKEND": "openai"},
        ):
            return Assistant()

    # 1. Persistent To-Do list + Undo + Briefing integration
    def test_todo_list_commands_and_undo(self):
        assistant = self.make_assistant()

        added = assistant.prepare_reply("Add task Buy oat milk")
        self.assertIn("Added task", added.text)
        self.assertEqual(len(assistant.todos.list()), 1)

        # Single-step Undo removes the last added task
        undone = assistant.prepare_reply("Undo")
        self.assertIn("Undid task", undone.text)
        self.assertEqual(len(assistant.todos.list()), 0)

        assistant.prepare_reply("Add task Review PR #12")
        assistant.prepare_reply("Put eggs on my shopping list")
        listed = assistant.prepare_reply("Show my tasks")
        self.assertIn("Review PR #12", listed.text)
        self.assertIn("eggs", listed.text)

        brief = assistant.daily_briefing()
        self.assertIn("Open tasks (2)", brief.text)

        done_reply = assistant.prepare_reply("Complete task 1")
        self.assertIn("Completed task", done_reply.text)
        self.assertEqual(len(assistant.todos.list(include_done=False)), 1)

        cleared_done = assistant.prepare_reply("Clear completed tasks")
        self.assertIn("Removed 1 completed task", cleared_done.text)

        # Voice clear all tasks requires confirmation when > 1 item
        assistant.prepare_reply("Add task Walk dog")
        prompt = assistant.prepare_reply("Clear all tasks", recorded=True)
        self.assertIn("Say 'confirm'", prompt.text)
        confirmed = assistant.prepare_reply("Confirm", recorded=True)
        self.assertIn("Cleared 2 tasks", confirmed.text)
        self.assertEqual(len(assistant.todos.list(include_done=True)), 0)

    # 2. Wi-Fi, Bluetooth, Dark/Light mode, Lock Screen, Confirmed Power Actions
    def test_desktop_toggles_and_guarded_power_actions(self):
        with patch("theia.desktop.shutil.which", return_value="/usr/bin/nmcli"), patch(
            "theia.desktop.subprocess.run",
            return_value=SimpleNamespace(stdout="enabled\n"),
        ) as run_mock:
            self.assertEqual(local_reply("check wifi"), "Wi-Fi is enabled.")
            self.assertEqual(local_reply("turn off wifi"), "Wi-Fi turned off.")
            self.assertEqual(run_mock.call_count, 2)

        with patch("theia.desktop.shutil.which", return_value="/usr/bin/bluetoothctl"), patch(
            "theia.desktop.subprocess.run",
            return_value=SimpleNamespace(stdout="Controller AA:BB\n\tPowered: yes\n"),
        ):
            self.assertEqual(local_reply("check bluetooth"), "Bluetooth is on.")
            self.assertEqual(local_reply("turn off bluetooth"), "Bluetooth turned off.")

        with patch("theia.desktop.shutil.which", return_value="/usr/bin/gsettings"), patch(
            "theia.desktop.subprocess.run",
            return_value=SimpleNamespace(stdout="'prefer-dark'\n"),
        ):
            self.assertEqual(local_reply("toggle dark mode"), "Switched desktop to light mode.")
            self.assertEqual(local_reply("dark mode"), "Switched desktop to dark mode.")

        with patch("theia.desktop.shutil.which", return_value="/usr/bin/loginctl"), patch(
            "theia.desktop.subprocess.run"
        ) as lock_run:
            self.assertEqual(local_reply("lock screen"), "Screen locked.")
            lock_run.assert_called_once()

        # Shutdown / Suspend require confirmation
        assistant = self.make_assistant()
        with patch("theia.desktop.shutil.which", return_value="/usr/bin/systemctl"), patch(
            "theia.desktop.subprocess.Popen"
        ) as popen:
            prompt = assistant.prepare_reply("shut down", recorded=True)
            self.assertIn("Say 'confirm'", prompt.text)
            popen.assert_not_called()

            abort = assistant.prepare_reply("cancel", recorded=True)
            self.assertIn("Cancelled power action", abort.text)
            popen.assert_not_called()

            assistant.prepare_reply("suspend", recorded=False)
            popen.assert_not_called()
            exec_reply = assistant.prepare_reply("confirm", recorded=False)
            self.assertIn("Putting system to sleep", exec_reply.text)
            popen.assert_called_once()
            self.assertEqual(popen.call_args.args[0][-1], "suspend")

    # 3. Stopwatch & Date Math
    def test_stopwatch_and_date_math(self):
        assistant = self.make_assistant()
        with patch("theia.assistant.time.monotonic", side_effect=[100.0, 105.5, 112.0, 120.2]):
            self.assertEqual(assistant.prepare_reply("start stopwatch").text, "Stopwatch started.")
            self.assertIn("Lap 1: 00:05.5", assistant.prepare_reply("lap").text)
            self.assertIn("00:12.0 (1 lap)", assistant.prepare_reply("check stopwatch").text)
            self.assertIn("Stopwatch stopped at 00:20.2 with 1 lap", assistant.prepare_reply("stop stopwatch").text)

        self.assertIn("Stopwatch is not running", assistant.prepare_reply("stop stopwatch").text)

        base = date(2026, 12, 6)
        self.assertEqual(
            date_math_reply("how many days until Christmas", today=base),
            "There are 19 days until December 25, 2026.",
        )
        self.assertEqual(
            date_math_reply("what date is in 2 weeks", today=base),
            "In 2 weeks, it will be Sunday, December 20, 2026.",
        )
        self.assertEqual(
            date_math_reply("what day is 10 days ago", today=base),
            "10 days ago was Thursday, November 26, 2026.",
        )
        self.assertEqual(
            date_math_reply("days until 2026-12-07", today=base),
            "There is 1 day until December 07, 2026.",
        )
        self.assertIn("days until", local_reply("how many days until Dec 25"))

    # 4. Clipboard utilities & Chat Transcript Export
    def test_clipboard_utilities_and_export_chat(self):
        self.assertIn("3 words", clipboard_stats_reply("hello world\nthere"))
        with self.assertRaises(AssistantError):
            format_clipboard_json("{bad json")
        formatted = format_clipboard_json('{"b":2,"a":1}')
        self.assertIn('\n  "b": 2', formatted)

        cleaned = clean_clipboard_url("https://example.com/post?id=42&utm_source=twitter&fbclid=xyz#top")
        self.assertEqual(cleaned, "https://example.com/post?id=42#top")

        assistant = self.make_assistant()
        written = []
        assistant.read_clipboard = lambda cancel=None: '{"k":"v"}'
        assistant.write_clipboard = lambda text, cancel=None: written.append(text)
        res = assistant.prepare_reply("Format JSON in clipboard")
        self.assertIn("Formatted JSON and updated clipboard", res.text)
        self.assertEqual(len(written), 1)

        with self.assertRaises(AssistantError):
            assistant.export_chat(self.tmp_path / "exports")

        assistant.history = [
            {"role": "user", "content": "Hello Theia"},
            {"role": "assistant", "content": "Hi! Ready to help."},
        ]
        out_file = assistant.export_chat(self.tmp_path / "exports")
        self.assertTrue(out_file.is_file())
        content = out_file.read_text(encoding="utf-8")
        self.assertIn("# Theia Chat Transcript", content)
        self.assertIn("Hello Theia", content)
        self.assertIn("Hi! Ready to help.", content)

    # 5. Categorized Help, Command Palette, Briefing on Launch
    def test_help_topics_command_palette_and_launch_briefing(self):
        self.assertIn("Ctrl+K", local_reply("help shortcuts"))
        self.assertIn("add task", local_reply("help tasks"))
        self.assertIn("lock screen", local_reply("help system"))

        app = QApplication.instance() or QApplication([])
        style_application(app)
        assistant = self.make_assistant()
        assistant.bookmarks.add("docs", "https://docs.python.org")
        assistant.notes.add("Morning standup")

        palette = CommandPaletteDialog(assistant, None)
        palette.search.setText("docs")
        self.assertGreaterEqual(palette.results.count(), 1)
        palette.accept_selected()
        self.assertIn("docs", palette.selected_command)
        palette.deleteLater()

        prefs = assistant.preferences
        prefs.set("briefing_on_launch", True)
        ui_assistant = SimpleNamespace(
            chat_status="Local commands",
            prepare_reply=Mock(return_value=Reply("ok", "ok")),
            reminders=SimpleNamespace(take_due=lambda: []),
            speaking_pace=lambda text: tone_for_message(text).length_scale,
            transcribe=Mock(return_value=""),
            whisper=None,
            interruption=SimpleNamespace(route=None),
            voice_backend="whisper",
            voice_unavailable_reason="Mic offline",
            preferences=prefs,
            clipboard_ring=assistant.clipboard_ring,
            voice_model_name=lambda: None,
            daily_briefing=assistant.daily_briefing,
        )
        window = Window(ui_assistant)
        self.addCleanup(window.close)
        window.show()
        QTest.qWait(30)
        self.assertIn("Morning standup", window.transcript.toPlainText())


if __name__ == "__main__":
    unittest.main()
