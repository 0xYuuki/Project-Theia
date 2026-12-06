import json
import os
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from theia.assistant import Assistant, Reply, voice_reply
from theia.audio import encode_wav
from theia.dialogs import SettingsDialog
from theia.errors import AssistantError, NoSpeechDetected
from theia.guardrails import HALLUCINATION_CORRECTION, PendingConfirmation, guard_action_hallucination, strip_json_fences
from theia.memory import MAX_FACTS, Memory
from theia.modelfile import CUSTOM_MODEL_NAME, create_theia_model, export_training_jsonl, render_modelfile
from theia.preferences import Preferences
from theia.recaps import Recap
from theia.ui import Window, style_application
from theia.whisper import WhisperTranscriber, is_hallucination


class GuardrailsAndPersonaTests(unittest.TestCase):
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
        self.assistant.ollama.model = "qwen3:1.7b"

    def test_modelfile_generation_create_and_jsonl_export(self):
        rendered = render_modelfile("qwen3:1.7b")
        self.assertIn("FROM qwen3:1.7b", rendered)
        self.assertIn("PARAMETER temperature 0.35", rendered)
        self.assertIn("Theia", rendered)

        response = MagicMock(status=200)
        response.__enter__.return_value = response
        response.read.return_value = b'{"status":"success"}'
        modelfile_path = self.config_dir / "Modelfile"

        with patch("theia.modelfile.HTTPConnection") as connect:
            connection = connect.return_value
            connection.getresponse.return_value = response
            built = create_theia_model("qwen3:1.7b", CUSTOM_MODEL_NAME, modelfile_path=modelfile_path)

        self.assertEqual(built, CUSTOM_MODEL_NAME)
        self.assertTrue(modelfile_path.is_file())
        connect.assert_called_once_with("127.0.0.1", 11434, timeout=180)
        req_method, req_path = connection.request.call_args.args
        self.assertEqual((req_method, req_path), ("POST", "/api/create"))
        body = json.loads(connection.request.call_args.kwargs["body"])
        self.assertEqual(body["model"], CUSTOM_MODEL_NAME)
        self.assertEqual(body["from"], "qwen3:1.7b")
        self.assertFalse(body["stream"])

        jsonl_path = self.config_dir / "training.jsonl"
        count = export_training_jsonl(
            jsonl_path,
            memory_facts=["Name is Yuuki"],
            recaps=[Recap("Roadmap", "Decided to focus on voice reliability.")],
        )
        self.assertGreaterEqual(count, 4)
        lines = jsonl_path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), count)
        self.assertIn("Yuuki", lines[2])

    def test_assistant_build_persona_model_persists_preference(self):
        with patch("theia.assistant.create_theia_model", return_value=CUSTOM_MODEL_NAME) as create:
            reply = self.assistant.reply("Build your custom model")
        self.assertIn(CUSTOM_MODEL_NAME, reply)
        self.assertEqual(self.assistant.ollama.model, CUSTOM_MODEL_NAME)
        self.assertEqual(self.preferences.get("ollama_persona"), "theia")
        create.assert_called_once()

        with patch.dict(os.environ, {}, clear=True), patch(
            "theia.assistant.dotenv_values", return_value={"THEIA_CHAT_BACKEND": "ollama"},
        ):
            restarted = Assistant(preferences=Preferences(self.preferences.path))
        self.assertEqual(restarted.ollama.model, CUSTOM_MODEL_NAME)

    def test_personal_memory_persistence_and_context_injection(self):
        self.assertIn("Yuuki", self.assistant.reply("Remember that my name is Yuuki"))
        self.assertIn("already remember", self.assistant.reply("Remember my name is Yuuki"))
        # "remember to ..." should NOT silently save as memory fact
        self.assistant.ollama.reply.return_value = "To set a reminder, say remind me to buy milk."
        self.assistant.reply("Remember to buy milk")
        self.assertEqual(len(self.assistant.memory.list()), 1)

        self.assistant.reply("Remember I use Fedora")
        listed = self.assistant.reply("What do you remember about me?")
        self.assertIn("Yuuki", listed)
        self.assertIn("Fedora", listed)

        self.assistant.ollama.reply.return_value = "Hi Yuuki!"
        self.assistant.reply("Hello!")
        messages = self.assistant.ollama.reply.call_args.args[0]
        self.assertIn("user_profile", str(messages))
        self.assertIn("Yuuki", str(messages))

        self.assertIn("Forgot 1", self.assistant.reply("Forget Fedora"))
        self.assertEqual(len(self.assistant.memory.list()), 1)
        self.assertIn("Forgot 1", self.assistant.reply("Clear my memory"))
        self.assertEqual(self.assistant.memory.list(), [])

    def test_memory_bounds_oldest_facts(self):
        mem = Memory(self.config_dir / "mem.sqlite3")
        for i in range(MAX_FACTS + 5):
            mem.remember(f"Fact {i}")
        facts = mem.list()
        self.assertEqual(len(facts), MAX_FACTS)
        self.assertEqual(facts[0].fact, "Fact 5")

    def test_whisper_hallucination_filtering(self):
        for phantom in ("", "   ", "...", "[BLANK_AUDIO]", "(music)", "(sighs)", "Thanks for watching.", "Subtitles by XYZ"):
            with self.subTest(phantom=phantom):
                self.assertTrue(is_hallucination(phantom))
        self.assertFalse(is_hallucination("Check memory."))
        self.assertFalse(is_hallucination("Thank you"))

        audio = encode_wav(b"\x00\x20\x00\xe0" * 8000, 16000)
        with (
            patch("theia.whisper.shutil.which", return_value="/path/to/whisper-cli"),
            patch("theia.whisper.Path.is_file", return_value=True),
            patch("theia.whisper.subprocess.run", return_value=SimpleNamespace(stdout=b"[BLANK_AUDIO]\n")),
        ):
            whisper = WhisperTranscriber({})
            with self.assertRaises(NoSpeechDetected):
                whisper.transcribe(audio)

    def test_voice_json_fence_repair_and_action_hallucination_guardrail(self):
        fenced = '```json\n{"speech": "Short answer.", "display": "Full detailed answer."}\n```'
        self.assertEqual(strip_json_fences(fenced), '{"speech": "Short answer.", "display": "Full detailed answer."}')
        self.assertEqual(voice_reply(fenced), Reply("Full detailed answer.", "Short answer."))

        with self.assertRaisesRegex(AssistantError, "unreadable answer"):
            voice_reply("```json\n{bad\n```")

        self.assertEqual(
            guard_action_hallucination("I've set a reminder for 5 PM."),
            HALLUCINATION_CORRECTION,
        )
        self.assertEqual(guard_action_hallucination("open firefox"), "open firefox")

        self.assistant.ollama.reply.return_value = "I've set your timer for 10 minutes."
        reply = self.assistant.reply("Can you make a countdown thing?")
        self.assertEqual(reply, HALLUCINATION_CORRECTION)

    def test_voice_reminder_cancellation_and_bulk_confirmation(self):
        now = datetime(2026, 12, 6, 10, 0).timestamp()
        self.assistant.reminders.add(now + 600, "Check the oven")
        self.assistant.reminders.add(now + 1200, "Call dentist")
        self.assistant.reminders.add(now + 1800, "Stand up")

        self.assertIn("Stand up", self.assistant.reply("Cancel last reminder", recorded=True))
        self.assertEqual(len(self.assistant.reminders.pending()), 2)

        self.assertIn("Check the oven", self.assistant.reply("Cancel my reminder about oven", recorded=True))
        self.assertEqual([r.label for r in self.assistant.reminders.pending()], ["Call dentist"])

        # Add a second item to trigger voice bulk confirmation
        self.assistant.reminders.add(now + 2400, "Water plants")
        prompt = self.assistant.reply("Cancel all reminders", recorded=True)
        self.assertIn("Say 'confirm'", prompt)
        self.assertEqual(len(self.assistant.reminders.pending()), 2)

        self.assertIn("kept them", self.assistant.reply("Cancel", recorded=True))
        self.assertEqual(len(self.assistant.reminders.pending()), 2)

        prompt2 = self.assistant.reply("Cancel all reminders", recorded=True)
        self.assertIn("Say 'confirm'", prompt2)
        self.assertIn("Cancelled 2 reminders", self.assistant.reply("Confirm", recorded=True))
        self.assertEqual(self.assistant.reminders.pending(), [])

    def test_voice_notes_bulk_confirmation_and_expiry(self):
        self.assistant.notes.add("Note one")
        self.assistant.notes.add("Note two")
        prompt = self.assistant.reply("Clear my notes", recorded=True)
        self.assertIn("Say 'confirm'", prompt)
        self.assertEqual(len(self.assistant.notes.list()), 2)
        self.assertIn("Cleared 2 notes", self.assistant.reply("Yes", recorded=True))
        self.assertEqual(self.assistant.notes.list(), [])

        conf = PendingConfirmation()
        conf.request("clear_all_notes", "Confirm?", now=100)
        self.assertIsNone(conf.consume("Confirm", now=161))

    def test_startup_preferences_and_voice_ui_actions(self):
        self.assertFalse(self.preferences.get("speak_by_default"))
        self.assertFalse(self.preferences.get("hands_free_startup"))

        self.preferences.set("speak_by_default", True)
        self.assistant.whisper = SimpleNamespace(unavailable_reason="", transcribe=Mock(return_value=""))
        window = Window(self.assistant)
        self.addCleanup(window.close)
        self.addCleanup(window.pool.waitForDone)
        self.assertTrue(window.voice.isChecked())
        self.assertFalse(window.hands_free.isChecked())

        # Voice toggle actions sync with UI
        reply_off = self.assistant.prepare_reply("Turn off speaking")
        self.assertEqual(reply_off.action, "voice_off")
        window.apply_reply_action(reply_off.action)
        self.assertFalse(window.voice.isChecked())

        reply_on = self.assistant.prepare_reply("Turn on speaking")
        self.assertEqual(reply_on.action, "voice_on")
        window.apply_reply_action(reply_on.action)
        self.assertTrue(window.voice.isChecked())

        # Global keyboard shortcuts
        with patch("theia.wake.listen_for_speech", side_effect=lambda stop, **_: (stop.wait(1), None)[1]):
            window.toggle_hands_free_shortcut()
            self.assertTrue(window.hands_free.isChecked())
            window.toggle_hands_free_shortcut()
            self.assertFalse(window.hands_free.isChecked())
        dialog = SettingsDialog(self.preferences, window, ollama_enabled=True)
        self.addCleanup(dialog.deleteLater)
        dialog.build_model()
        self.assertEqual(dialog.audio_action, "build_model")

    def test_stress_edge_cases_and_malformed_configs(self):
        from theia.commands import safe_math_reply
        from theia.ollama import parse_ollama_host
        from theia.wake import WakeJob
        import queue

        # Malformed OLLAMA_HOST values must never crash startup
        self.assertEqual(parse_ollama_host("https://bad:port"), ("127.0.0.1", 11434))
        self.assertEqual(parse_ollama_host(":::invalid"), ("127.0.0.1", 11434))
        self.assertEqual(parse_ollama_host("0.0.0.0:11434"), ("127.0.0.1", 11434))

        # Complex and non-finite math must be rejected safely
        self.assertIsNone(safe_math_reply("calculate (-1) ** 0.5"))
        self.assertIsNone(safe_math_reply("calculate 1e308 * 10"))

        # Battery OSError must not crash
        with patch("theia.commands.psutil.sensors_battery", side_effect=OSError("acpi error")):
            self.assertEqual(self.assistant.reply("Check battery"), "Battery status is unavailable.")

        # Hands-free voice command must refuse when Whisper is unavailable
        self.assistant.whisper = SimpleNamespace(unavailable_reason="Install whisper.", transcribe=Mock())
        denied = self.assistant.prepare_reply("Turn on hands-free")
        self.assertIsNone(denied.action)
        self.assertIn("Install whisper", denied.text)

        # Reminder matching strips leading articles and prompts when query omitted
        now = datetime(2026, 12, 6, 10, 0).timestamp()
        self.assistant.reminders.add(now + 600, "oven")
        self.assertIn("Cancelled reminder: oven", self.assistant.reply("Cancel my reminder about the oven"))
        self.assertIn("Which reminder should I cancel", self.assistant.reply("Cancel my reminder"))

        # WakeJob stops immediately on hands_free_off without looping back to mic
        transcripts = iter(["Hey Theia, turn off hands-free", "Should never be read"])
        self.assistant.whisper = SimpleNamespace(unavailable_reason="", transcribe=lambda w, **_: next(transcripts))
        job = WakeJob(self.assistant, False, None, queue.Queue())
        with patch("theia.wake.listen_for_speech", return_value=b"wav"):
            job.run()
        self.assertTrue(job.stop.is_set())
        self.assertEqual(next(transcripts), "Should never be read")
