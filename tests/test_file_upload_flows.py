import json
import os
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from theia.assistant import Assistant
from theia.documents import Document
from theia.preferences import Preferences
from theia.ui import Window, style_application


class FileUploadFlowsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        style_application(cls.app)

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def make_local_assistant(self):
        env = {"XDG_CONFIG_HOME": self.tmp.name, "XDG_DATA_HOME": self.tmp.name}
        with patch.dict(os.environ, env, clear=True), patch(
            "theia.assistant.dotenv_values",
            return_value={"THEIA_CHAT_BACKEND": "ollama", "THEIA_VOICE_BACKEND": "openai"},
        ):
            assistant = Assistant(preferences=Preferences(self.root / "preferences.json"))
        assistant.ollama = Mock()
        return assistant

    def wait_for_idle(self, window):
        deadline = time.monotonic() + 3.0
        while window.job is not None and time.monotonic() < deadline:
            QTest.qWait(10)
        self.assertIsNone(window.job)

    def test_code_data_and_image_attachments_load_cleanly(self):
        py_file = self.root / "script.py"
        py_file.write_text("def greet():\n    return 'hello theia'\n", encoding="utf-8")
        doc_py = Document.load(py_file)
        self.assertEqual(doc_py.name, "script.py")
        self.assertIn("greet", doc_py.excerpts[0].text)

        csv_file = self.root / "data.csv"
        csv_file.write_text("name,score\nAlice,99\n", encoding="utf-8")
        doc_csv = Document.load(csv_file)
        self.assertEqual(doc_csv.name, "data.csv")

        img_file = self.root / "photo.png"
        img_file.write_bytes(b"\x89PNG\r\n\x1a\nfake")
        with patch("theia.vision.ocr_image_bytes", return_value="Receipt Total $42"):
            doc_ocr = Document.load(img_file)
            self.assertEqual(doc_ocr.name, "photo.png")
            self.assertIn("Receipt Total", doc_ocr.excerpts[0].text)

        with patch("theia.vision.ocr_image_bytes", return_value=None):
            doc_vis = Document.load(img_file)
            self.assertIsNotNone(doc_vis.image_bytes)
            with patch("theia.vision.vision_ollama_reply", return_value="A sample chart.") as vis:
                answer, evidence = doc_vis.answer(Mock(), "What is in this?", None, vision_model="llava:7b")
                self.assertEqual(answer, "A sample chart.")
                self.assertEqual(evidence, ())
                vis.assert_called_once()

    def test_send_uploaded_file_alone_and_with_prompt(self):
        note = self.root / "roadmap.md"
        quote = "Launch beta on July 1."
        note.write_text(f"# Plan\n{quote}\n", encoding="utf-8")

        assistant = self.make_local_assistant()
        assistant.ollama.reply.return_value = json.dumps(
            {"answer": "Beta launches July 1.", "sources": [{"id": 1, "quote": quote}]},
        )

        window = Window(assistant)
        self.addCleanup(window.close)
        window.show()

        # 1. Attach file -> click Send with empty prompt -> defaults cleanly to summarize
        window.change_attachment(str(note))
        self.wait_for_idle(window)
        self.assertEqual(window.file_label.text(), "roadmap.md")
        self.assertIn("Attached roadmap.md", window.transcript.toPlainText())

        window.send.click()
        self.wait_for_idle(window)
        transcript = window.transcript.toPlainText()
        self.assertIn("[File: roadmap.md]", transcript)
        self.assertIn("Beta launches July 1.", transcript)

        # 2. Send uploaded file together with an explicit custom prompt
        window.entry.setText("When is beta launch?")
        window.send.click()
        self.wait_for_idle(window)
        self.assertIn("When is beta launch?", window.transcript.toPlainText())

    def test_prompt_entered_while_file_is_loading_queues_and_sends(self):
        note = self.root / "notes.txt"
        quote = "Budget is 5000 USD."
        note.write_text(quote, encoding="utf-8")

        assistant = self.make_local_assistant()
        assistant.ollama.reply.return_value = json.dumps(
            {"answer": "The budget is 5000 USD.", "sources": [{"id": 1, "quote": quote}]},
        )
        gate = Event()
        real_set_doc = assistant.set_document

        def slow_set_doc(path, *, cancel=None):
            gate.wait(timeout=1.5)
            return real_set_doc(path, cancel=cancel)

        assistant.set_document = slow_set_doc
        window = Window(assistant)
        self.addCleanup(window.close)
        window.show()

        window.change_attachment(str(note))
        self.assertIsNotNone(window.job)
        window.entry.setText("What is the budget?")
        QTest.keyClick(window.entry, Qt.Key.Key_Return)
        self.assertIsNotNone(window.queued_prompt)

        gate.set()
        self.wait_for_idle(window)
        self.assertIsNone(window.queued_prompt)
        transcript = window.transcript.toPlainText()
        self.assertIn("What is the budget?", transcript)
        self.assertIn("The budget is 5000 USD.", transcript)


if __name__ == "__main__":
    unittest.main()
