import os
import socket
import uuid
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from theia.assistant import Assistant, Reply
from theia.commands import local_reply
from theia.desktop import check_services_reply, save_screenshot_file
from theia.devtools import (
    base64_decode_text, base64_encode_text, check_local_port, devtools_reply,
    generate_password_text, generate_uuid_text, hash_text,
)
from theia.errors import AssistantError
from theia.tone import tone_for_message
from theia.ui import Window, style_application


class Wave3FeaturesTests(unittest.TestCase):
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

    # 1. Developer & Crypto helpers + Assistant clipboard integration
    def test_devtools_helpers_and_clipboard_commands(self):
        parsed = uuid.UUID(generate_uuid_text())
        self.assertEqual(parsed.version, 4)

        pw = generate_password_text(20)
        self.assertEqual(len(pw), 20)
        self.assertTrue(any(c.isupper() for c in pw))
        self.assertTrue(any(c.islower() for c in pw))
        self.assertTrue(any(c.isdigit() for c in pw))

        encoded = base64_encode_text("hello theia")
        self.assertEqual(encoded, "aGVsbG8gdGhlaWE=")
        self.assertEqual(base64_decode_text(encoded), "hello theia")
        with self.assertRaises(AssistantError):
            base64_decode_text("!!!invalid!!!")

        self.assertEqual(len(hash_text("sha256", "abc")), 64)
        self.assertEqual(len(hash_text("md5", "abc")), 32)

        self.assertIn("Base64: aGk=", devtools_reply("base64 encode hi"))
        self.assertIn("URL encoded: a%20b%26c", devtools_reply("url encode a b&c"))
        self.assertIn("URL decoded: a b&c", devtools_reply("url decode a%20b%26c"))
        self.assertIn("SHA256:", devtools_reply("sha256 hello"))

        # Check local port listener directly using a temporary bound socket
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
            srv.bind(("127.0.0.1", 0))
            srv.listen(1)
            port = srv.getsockname()[1]
            self.assertIn("open (listening)", check_local_port(port))
            self.assertIn("open (listening)", local_reply(f"check port {port}"))

        assistant = self.make_assistant()
        written = []
        assistant.read_clipboard = lambda cancel=None: "secret payload"
        assistant.write_clipboard = lambda text, cancel=None: written.append(text)

        uuid_res = assistant.prepare_reply("generate uuid")
        self.assertIn("Generated UUID (copied)", uuid_res.text)
        self.assertEqual(len(written), 1)

        pw_res = assistant.prepare_reply("generate password 24")
        self.assertIn("24-char password", pw_res.text)
        self.assertEqual(len(written[-1]), 24)
        # Ensure spoken text does not leak the password
        self.assertNotIn(written[-1], pw_res.speech)

        b64_res = assistant.prepare_reply("base64 encode clipboard")
        self.assertIn(base64_encode_text("secret payload"), b64_res.text)

        hash_res = assistant.prepare_reply("sha256 clipboard")
        self.assertIn(hash_text("sha256", "secret payload"), hash_res.text)

        self.assertIn("base64", local_reply("help dev"))

    # 2. Services check & Screenshot saving
    def test_services_check_and_screenshot_save(self):
        with patch("theia.desktop.shutil.which", return_value="/usr/bin/systemctl"), patch(
            "theia.desktop.subprocess.run",
            return_value=SimpleNamespace(stdout="active\n", returncode=0),
        ):
            res = check_services_reply()
            self.assertIn("ollama: active", res)
            self.assertIn("pipewire: active", res)
            self.assertIn("ollama: active", local_reply("check services"))

        with patch("theia.desktop.capture_screen_png", return_value=b"\x89PNG\r\n\x1a\nfake"):
            saved = save_screenshot_file(self.tmp_path / "shots")
            self.assertTrue(saved.is_file())
            self.assertEqual(saved.read_bytes(), b"\x89PNG\r\n\x1a\nfake")

    # 3. Text-to-speech WAV export
    def test_export_speech_wav(self):
        assistant = self.make_assistant()
        with patch("theia.assistant.render_speech", return_value=b"RIFFfakewav") as render:
            out_wav = assistant.export_speech_wav("Hello world", directory=self.tmp_path / "audio")
            self.assertTrue(out_wav.is_file())
            self.assertEqual(out_wav.read_bytes(), b"RIFFfakewav")
            render.assert_called_once()

            assistant.read_clipboard = lambda cancel=None: "Clip text"
            with patch.object(assistant, "export_speech_wav", return_value=out_wav) as exp:
                reply = assistant.prepare_reply("read clipboard to wav")
                self.assertIn("Saved speech audio", reply.text)
                exp.assert_called_once_with("Clip text")

    # 4. Always-on-top preference & Window pin/unpin
    def test_always_on_top_pin_and_unpin(self):
        app = QApplication.instance() or QApplication([])
        style_application(app)
        assistant = self.make_assistant()

        pin_reply = assistant.prepare_reply("pin window")
        self.assertEqual(pin_reply.action, "pin_window")
        self.assertTrue(assistant.preferences.get("always_on_top"))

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
            preferences=assistant.preferences,
            clipboard_ring=assistant.clipboard_ring,
            voice_model_name=lambda: None,
        )
        window = Window(ui_assistant)
        self.addCleanup(window.close)
        window.show()
        self.assertTrue(bool(window.windowFlags() & Qt.WindowType.WindowStaysOnTopHint))

        window.apply_reply_action("unpin_window")
        self.assertFalse(bool(window.windowFlags() & Qt.WindowType.WindowStaysOnTopHint))


if __name__ == "__main__":
    unittest.main()
