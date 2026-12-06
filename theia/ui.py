import inspect
import os
import time
from html import escape
from pathlib import Path
from queue import Empty, Queue
from threading import Event, Thread

import psutil
from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontDatabase, QIcon, QKeySequence, QPalette, QShortcut
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QMainWindow, QMenu, QPlainTextEdit, QProgressBar, QPushButton, QSizePolicy, QSystemTrayIcon,
    QTextBrowser, QVBoxLayout, QWidget,
)

from theia import NAME
from theia.appearance import STYLE, BrandMark, VoiceOrb
from theia.assistant import COPY_COMMAND, Assistant
from theia.audio import play_chime, record, speak, speak_stream
from theia.clipboard import ClipboardReader
from theia.commands import system_usage
from theia.dialogs import CommandPaletteDialog, RecapEditor, RecapsDialog, RemindersDialog, SettingsDialog
from theia.errors import AssistantError, OperationCancelled
from theia.ipc import TriggerServer
from theia.live_transcript import PreviewDecoder, PreviewTake
from theia.pacing import FileFeedback
from theia.reminders import send_notification
from theia.wake import FOLLOW_UP_STATUS, WakeJob


VOICE_PREVIEW = "Hi, I'm Theia. I'm ready when you are."


def _voice_kwargs(assistant):
    voice_name_fn = getattr(assistant, "voice_model_name", None)
    voice_name = voice_name_fn() if callable(voice_name_fn) else None
    return {"voice_name": voice_name} if voice_name else {}


class JobSignals(QObject):
    status = Signal(str)
    message = Signal(str, str)
    heard = Signal(str)
    level = Signal(float)
    attached = Signal(str)
    recap = Signal(str)
    action = Signal(str)
    finished = Signal()


class Job(QRunnable):
    def __init__(self, assistant, message, stop, voice, *, preview=False, preview_decoder=None,
                 corrected=False, attachment=None, action=None):
        super().__init__()
        self.assistant = assistant
        self.message = message
        self.stop = stop
        self.cancel = Event()
        self.playback = Event()
        self.voice = voice
        self.preview = preview
        self.preview_decoder = preview_decoder
        self.corrected = corrected
        self.attachment = attachment
        self.action = action
        self.signals = JobSignals()

    def abort(self):
        self.cancel.set()
        self.stop_speaking()
        if self.stop is not None:
            self.stop.set()

    def stop_speaking(self):
        self.playback.set()

    def run(self):
        try:
            if self.cancel.is_set():
                return
            voice_kw = _voice_kwargs(self.assistant)
            if self.action == "announce_reminder":
                speak(self.message, cancel=self.playback, length_scale=self.assistant.speaking_pace(""), **voice_kw)
                return
            if self.action == "draft_recap":
                text = self.assistant.draft_recap()
                if not self.cancel.is_set():
                    self.signals.recap.emit(text)
                return
            if self.action == "sound_check":
                self.assistant.interruption.check(
                    self.assistant.whisper, self.cancel, self.playback, self.signals.status.emit,
                )
                self.signals.message.emit("System", "Sound check passed. Spoken interruption is on for this session.")
                return
            if self.action == "build_model":
                self.signals.status.emit("Building AI")
                target = self.assistant.build_persona_model()
                if not self.cancel.is_set():
                    self.signals.message.emit("System", f"Custom AI persona '{target}' built and activated.")
                return
            if self.attachment is not None:
                name = self.assistant.set_document(self.attachment or None, cancel=self.cancel)
                self.signals.attached.emit(name)
                return
            if self.preview:
                speak(VOICE_PREVIEW, cancel=self.playback, length_scale=self.assistant.speaking_pace(""), **voice_kw)
                return
            message = self.message
            prefs = getattr(self.assistant, "preferences", None)
            chimes = bool(prefs is not None and prefs.get("sound_chimes"))
            if self.stop is not None:
                if chimes:
                    play_chime("wake")
                wav = self.record_voice()
                if self.cancel.is_set():
                    return
                if chimes:
                    play_chime("done")
                self.signals.status.emit("Transcribing")
                message = self.assistant.transcribe(wav, cancel=self.cancel)
                if self.cancel.is_set():
                    return
                self.signals.heard.emit(message)
            self.signals.status.emit("Thinking")
            feedback = FileFeedback(self.signals.status.emit, speak, self.cancel, voice=self.voice)
            kwargs = {}
            if self.voice and prefs is not None and prefs.get("streaming_speech"):
                kwargs["stream_speech"] = lambda chunks: (
                    self.signals.status.emit("Speaking"),
                    speak_stream(
                        chunks,
                        cancel=self.playback,
                        length_scale=self.assistant.speaking_pace(message),
                        **voice_kw,
                    ),
                )
            answer = self.assistant.prepare_reply(
                message, recorded=self.stop is not None or self.corrected, cancel=self.cancel,
                spoken=self.voice, checking=feedback.checking, **kwargs,
            )
            if self.cancel.is_set():
                return
            reply_action = getattr(answer, "action", None)
            if reply_action and reply_action != "streamed":
                self.signals.action.emit(reply_action)
            self.signals.message.emit(NAME, answer.text)
            if (self.voice or reply_action == "voice_on") and reply_action not in ("voice_off", "streamed") and answer.speech:
                self.signals.status.emit("Speaking")
                speak(answer.speech, cancel=self.playback, length_scale=self.assistant.speaking_pace(message), **voice_kw)
        except OperationCancelled:
            pass
        except AssistantError as error:
            if self.attachment is not None:
                doc = getattr(self.assistant, "document", None)
                self.signals.attached.emit(doc.name if doc is not None else "")
            self.signals.message.emit("System", str(error))
        except Exception:
            self.signals.message.emit("System", "Something went wrong while processing that request.")
        finally:
            self.signals.finished.emit()

    def record_voice(self):
        kwargs = {}
        if "level_callback" in inspect.signature(record).parameters:
            kwargs["level_callback"] = self.signals.level.emit
        if self.preview_decoder is None:
            return record(self.stop, **kwargs)
        take = PreviewTake(self.preview_decoder, self.stop)
        try:
            return record(self.stop, snapshot=take.offer, **kwargs)
        finally:
            take.close()


def make_card():
    frame = QFrame(objectName="card")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(16, 14, 16, 14)
    layout.setSpacing(10)
    return frame, layout


class Window(QMainWindow):
    def __init__(self, assistant):
        super().__init__()
        self.assistant = assistant
        self.job = None
        self.listener = None
        self.closing = False
        self.force_quit = False
        self.tray = None
        self.trigger_server = None
        self.alert_cooldowns = {}
        self.last_heard = ""
        self.correcting = False
        self.queued_prompt = None
        self.reminders_dialog = None
        self.reminders_error = False
        self.announcements = Queue()
        self.reviewing_recap = False
        clipboard_reader = ClipboardReader(self)
        assistant.read_clipboard = clipboard_reader.read
        assistant.write_clipboard = clipboard_reader.write
        self.preview_decoder = None
        if assistant.whisper is not None:
            self.preview_decoder = PreviewDecoder(assistant.whisper.transcribe, self)
            self.preview_decoder.heard.connect(self.show_interim)
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(1)
        self.setWindowTitle(NAME)
        self.resize(980, 650)
        self.setMinimumSize(680, 560)
        self.setAcceptDrops(True)

        root = QWidget(objectName="root")
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(18, 16, 18, 18)
        layout.setSpacing(12)

        header = QHBoxLayout()
        header.setSpacing(10)
        header.addWidget(BrandMark())
        header.addWidget(QLabel(NAME, objectName="brand"))
        header.addWidget(QLabel(assistant.chat_status.upper(), objectName="chatMode"))
        header.addStretch()
        for label, handler in (
            ("Recaps", self.show_recaps),
            ("Reminders", self.show_reminders),
            ("Settings", self.show_settings),
        ):
            nav = QPushButton(label)
            nav.setProperty("variant", "ghost")
            nav.clicked.connect(handler)
            header.addWidget(nav)
        layout.addLayout(header)

        body = QHBoxLayout()
        body.setSpacing(12)
        body.addWidget(self.conversation_card(), 1)
        sidebar = QVBoxLayout()
        sidebar.setContentsMargins(0, 0, 0, 0)
        sidebar.setSpacing(12)
        sidebar.addWidget(self.voice_card(), 1)
        sidebar.addWidget(self.metrics_card())
        side = QWidget()
        side.setFixedWidth(272)
        side.setLayout(sidebar)
        body.addWidget(side)
        layout.addLayout(body, 1)

        self.add_message(NAME, "Online. Ready for voice or text commands.")
        self.monitor = QTimer(self)
        self.monitor.timeout.connect(self.update_metrics)
        self.monitor.timeout.connect(self.check_reminders)
        self.monitor.start(1000)
        self.update_metrics()
        self.check_reminders()
        self.clear_shortcut = QShortcut(QKeySequence("Ctrl+L"), self)
        self.clear_shortcut.activated.connect(self.clear_chat)
        self.escape_shortcut = QShortcut(QKeySequence("Escape"), self)
        self.escape_shortcut.activated.connect(self.handle_escape)
        self.record_shortcut = QShortcut(QKeySequence("Ctrl+Space"), self)
        self.record_shortcut.activated.connect(self.toggle_record_shortcut)
        self.hands_free_shortcut = QShortcut(QKeySequence("Ctrl+H"), self)
        self.hands_free_shortcut.activated.connect(self.toggle_hands_free_shortcut)
        self.speak_shortcut = QShortcut(QKeySequence("Ctrl+M"), self)
        self.speak_shortcut.activated.connect(self.voice.toggle)
        self.palette_shortcut = QShortcut(QKeySequence("Ctrl+K"), self)
        self.palette_shortcut.activated.connect(self.open_command_palette)
        self.setup_tray()
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.dataChanged.connect(self.record_clipboard_change)
        if os.environ.get("QT_QPA_PLATFORM") != "offscreen":
            self.setup_trigger_server()
        prefs = getattr(self.assistant, "preferences", None)
        if prefs is not None:
            if prefs.get("speak_by_default"):
                self.voice.setChecked(True)
            if prefs.get("hands_free_startup") and self.hands_free.isEnabled():
                self.hands_free.setChecked(True)
            if prefs.get("briefing_on_launch") and hasattr(self.assistant, "daily_briefing"):
                QTimer.singleShot(0, self.show_launch_briefing)
            if prefs.get("always_on_top"):
                self.apply_always_on_top(enabled=True)
        self.entry.setFocus()

    def apply_always_on_top(self, *, enabled=None):
        prefs = getattr(self.assistant, "preferences", None)
        if enabled is None:
            enabled = bool(prefs is not None and prefs.get("always_on_top"))
        was_visible = self.isVisible()
        current = bool(self.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
        if current != enabled:
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, enabled)
            if was_visible:
                self.show()

    def show_launch_briefing(self):
        if self.closing or not hasattr(self.assistant, "daily_briefing"):
            return
        briefing = self.assistant.daily_briefing()
        self.add_message(NAME, briefing.text)

    def open_command_palette(self):
        if self.closing:
            return
        dialog = CommandPaletteDialog(self.assistant, self)
        accepted = dialog.exec()
        command = dialog.selected_command
        dialog.deleteLater()
        if not accepted or not command:
            return
        if command.endswith(" "):
            self.entry.setText(command)
            self.entry.setFocus()
        elif self.job is None:
            self.send_message(command)

    def setup_tray(self):
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        mark = BrandMark()
        icon = QIcon(mark.grab())
        mark.deleteLater()
        tray = QSystemTrayIcon(icon, self)
        tray.setToolTip(NAME)
        menu = QMenu(self)
        show_action = menu.addAction(f"Show {NAME}")
        show_action.triggered.connect(self.restore_from_tray)
        hf_action = menu.addAction("Toggle Hands-free")
        hf_action.triggered.connect(self.toggle_hands_free_shortcut)
        menu.addSeparator()
        quit_action = menu.addAction("Quit")
        quit_action.triggered.connect(self.quit_from_tray)
        tray.setContextMenu(menu)
        tray.activated.connect(self.tray_activated)
        tray.show()
        self.tray = tray

    def tray_activated(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.restore_from_tray()

    def restore_from_tray(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def quit_from_tray(self):
        self.force_quit = True
        self.close()

    def setup_trigger_server(self, path=None):
        """Start the local trigger IPC server for OS-wide hotkeys."""
        if self.trigger_server is not None:
            return
        server = TriggerServer(self, path=path)
        server.triggered.connect(self.handle_trigger)
        try:
            server.start()
        except OSError:
            return
        self.trigger_server = server

    def handle_trigger(self, command):
        """Dispatch an external hotkey trigger command."""
        if self.closing:
            return
        if command == "show":
            self.restore_from_tray()
        elif command == "toggle-record":
            self.restore_from_tray()
            self.toggle_record_shortcut()
        elif command == "hands-free":
            self.toggle_hands_free_shortcut()

    def record_clipboard_change(self):
        """Record copied text into the in-memory clipboard ring when opted in."""
        prefs = getattr(self.assistant, "preferences", None)
        ring = getattr(self.assistant, "clipboard_ring", None)
        if prefs is None or ring is None or not prefs.get("clipboard_history"):
            return
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            ring.push(clipboard.text())

    def toggle_record_shortcut(self):
        if self.mic.isEnabled():
            self.microphone()

    def toggle_hands_free_shortcut(self):
        if self.hands_free.isEnabled():
            self.hands_free.toggle()

    def apply_reply_action(self, action):
        if self.closing:
            return
        if action == "voice_on":
            self.voice.setChecked(True)
        elif action == "voice_off":
            self.voice.setChecked(False)
        elif action == "hands_free_on":
            if self.hands_free.isEnabled():
                self.hands_free.setChecked(True)
        elif action == "hands_free_off":
            self.hands_free.setChecked(False)
        elif action == "clear_chat":
            self.transcript.clear()
        elif action == "open_palette":
            self.open_command_palette()
        elif action == "pin_window":
            self.apply_always_on_top(enabled=True)
        elif action == "unpin_window":
            self.apply_always_on_top(enabled=False)

    def clear_chat(self):
        if self.closing:
            return
        if self.job is not None:
            self.add_message("System", "Wait for the current turn to finish before clearing the chat.")
            return
        self.transcript.clear()
        if hasattr(self.assistant, "history"):
            self.assistant.history.clear()
        self.assistant.active_recap = None
        self.assistant.document_context = None
        turn = getattr(self.assistant, "reminder_turn", None)
        if turn is not None:
            turn.draft = None
        self.add_message("System", "Conversation cleared.")

    def handle_escape(self):
        if self.stop_voice.isEnabled():
            self.stop_speaking()
        elif self.job is not None:
            self.job.abort()
            if not self.closing:
                self.set_status("Cancelling…")
        elif self.correcting:
            self.cancel_correction()

    def conversation_card(self):
        card, chat = make_card()
        chat.setSpacing(8)

        self.transcript = QTextBrowser(objectName="transcript")
        self.transcript.setAcceptDrops(False)
        self.transcript.setAccessibleName("Conversation")
        self.transcript.document().setDocumentMargin(4)
        chat.addWidget(self.transcript, 1)

        attachment = QHBoxLayout()
        attachment.setSpacing(6)
        self.attach_button = QPushButton("+ File")
        self.attach_button.setProperty("variant", "micro")
        self.attach_button.setToolTip("Attach a local PDF, TXT, or Markdown file")
        self.attach_button.clicked.connect(self.choose_attachment)
        self.file_label = QLabel(objectName="muted")
        self.file_label.setTextFormat(Qt.TextFormat.PlainText)
        self.file_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.remove_file = QPushButton("×")
        self.remove_file.setProperty("variant", "micro")
        self.remove_file.setToolTip("Remove attached file")
        self.remove_file.clicked.connect(self.detach_file)
        self.remove_file.hide()
        attachment.addWidget(self.attach_button)
        attachment.addWidget(self.file_label, 1)
        attachment.addWidget(self.remove_file)
        self.explain_copy = QPushButton("Clipboard")
        self.explain_copy.setProperty("variant", "micro")
        self.explain_copy.setToolTip("Explain text currently in the clipboard")
        self.explain_copy.clicked.connect(self.explain_copied_text)
        attachment.addWidget(self.explain_copy)
        chat.addLayout(attachment)

        composer = QHBoxLayout()
        composer.setSpacing(8)
        self.entry = QLineEdit()
        self.entry.setAcceptDrops(False)
        self.entry.setPlaceholderText(f"Ask or command {NAME}…")
        self.entry.setAccessibleName("Message")
        self.entry.setMaxLength(4000)
        self.entry.returnPressed.connect(self.submit)
        self.send = QPushButton("Send", objectName="send")
        self.send.clicked.connect(self.submit)
        self.cancel_edit = QPushButton("Cancel")
        self.cancel_edit.setProperty("variant", "micro")
        self.cancel_edit.clicked.connect(self.cancel_correction)
        self.cancel_edit.hide()
        composer.addWidget(self.entry, 1)
        composer.addWidget(self.cancel_edit)
        composer.addWidget(self.send)
        chat.addLayout(composer)
        return card

    def voice_card(self):
        card, voice = make_card()
        voice.setSpacing(8)
        heading = QHBoxLayout()
        heading.addWidget(QLabel("VOICE", objectName="heading"))
        heading.addStretch()
        self.status = QLabel("Ready", objectName="status", alignment=Qt.AlignmentFlag.AlignRight)
        heading.addWidget(self.status)
        voice.addLayout(heading)

        self.core = VoiceOrb()
        voice.addWidget(self.core, 1)

        available = not self.assistant.voice_unavailable_reason
        self.voice_mode = "" if available else "Mic offline"
        self.voice_caption = QLabel(self.voice_mode, objectName="muted")
        self.voice_caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.voice_caption.setToolTip(self.assistant.voice_unavailable_reason)
        self.voice_caption.setVisible(not available)
        voice.addWidget(self.voice_caption)

        heard = QHBoxLayout()
        self.heard_label = QLabel("Last heard", objectName="muted")
        self.edit_heard = QPushButton("Edit")
        self.edit_heard.setProperty("variant", "micro")
        self.edit_heard.setEnabled(False)
        self.edit_heard.clicked.connect(self.correct_transcript)
        heard.addWidget(self.heard_label, 1)
        heard.addWidget(self.edit_heard)
        voice.addLayout(heard)
        self.heard_text = QPlainTextEdit(objectName="heard")
        self.heard_text.setAcceptDrops(False)
        self.heard_text.setReadOnly(True)
        self.heard_text.setAccessibleName("Voice transcript")
        self.heard_text.setPlaceholderText("Speech transcript…")
        self.heard_text.setFixedHeight(44)
        voice.addWidget(self.heard_text)

        self.mic = QPushButton("Record", objectName="record")
        self.mic.setEnabled(available)
        self.mic.setToolTip(
            self.assistant.voice_unavailable_reason
            or "Start recording a command. Click again to finish early."
        )
        self.mic.clicked.connect(self.microphone)
        voice.addWidget(self.mic)

        self.hands_free = QCheckBox("Hands-free")
        self.hands_free.setEnabled(available and self.assistant.voice_backend == "whisper")
        self.hands_free.setToolTip(
            "Say Hey Theia, Hello Theia, or Hi Theia. Audio stays on this computer."
            if self.hands_free.isEnabled()
            else "Hands-free listening requires offline Whisper transcription."
        )
        self.hands_free.toggled.connect(self.toggle_listening)
        voice.addWidget(self.hands_free)

        controls = QHBoxLayout()
        self.voice = QCheckBox("Speak")
        self.voice.toggled.connect(self.update_listener_voice)
        self.preview = QPushButton("Preview")
        self.preview.setProperty("variant", "micro")
        self.preview.clicked.connect(self.preview_voice)
        controls.addWidget(self.voice)
        controls.addStretch()
        controls.addWidget(self.preview)
        voice.addLayout(controls)

        self.stop_voice = QPushButton("Stop speaking", objectName="stopVoice")
        self.stop_voice.setEnabled(False)
        self.stop_voice.setVisible(False)
        self.stop_voice.setToolTip("Ctrl+Shift+S")
        self.stop_voice.setShortcut(QKeySequence("Ctrl+Shift+S"))
        self.stop_voice.clicked.connect(self.stop_speaking)
        voice.addWidget(self.stop_voice)
        return card

    def metrics_card(self):
        card, metrics = make_card()
        metrics.setContentsMargins(14, 10, 14, 12)
        metrics.setSpacing(6)
        grid = QHBoxLayout()
        grid.setSpacing(12)
        self.metrics = []
        for name, description in (("CPU", "CPU"), ("RAM", "RAM"), ("Disk", "DISK")):
            col = QVBoxLayout()
            col.setSpacing(4)
            row = QHBoxLayout()
            row.addWidget(QLabel(description, objectName="metricName"))
            row.addStretch()
            value = QLabel(objectName="metricValue")
            row.addWidget(value)
            col.addLayout(row)
            bar = QProgressBar(objectName=name)
            bar.setTextVisible(False)
            bar.setAccessibleName(description + " usage")
            bar.setFixedHeight(3)
            col.addWidget(bar)
            grid.addLayout(col, 1)
            self.metrics.append((value, bar))
        metrics.addLayout(grid)
        return card

    def update_metrics(self):
        usage_values = system_usage()
        for (value, bar), usage in zip(self.metrics, usage_values):
            value.setText(f"{usage:.0f}%")
            bar.setValue(round(usage))
        self.check_system_alerts(usage_values[2] if len(usage_values) >= 3 else 0)

    def check_system_alerts(self, disk_percent):
        """Emit throttled proactive alerts for low unplugged battery and high disk usage."""
        if self.closing:
            return
        prefs = getattr(self.assistant, "preferences", None)
        if prefs is None or not prefs.get("system_alerts"):
            return
        now = time.monotonic()
        cooldown = 1800.0
        if disk_percent >= 92 and (
            "disk" not in self.alert_cooldowns or now - self.alert_cooldowns["disk"] >= cooldown
        ):
            self.alert_cooldowns["disk"] = now
            self._emit_system_alert(f"Disk space is getting low ({disk_percent:.0f}% used).")
        try:
            battery = psutil.sensors_battery()
        except (OSError, NotImplementedError, AttributeError):
            battery = None
        if (
            battery is not None
            and not battery.power_plugged
            and battery.percent < 15
            and ("battery" not in self.alert_cooldowns or now - self.alert_cooldowns["battery"] >= cooldown)
        ):
            self.alert_cooldowns["battery"] = now
            self._emit_system_alert(f"Battery is low ({battery.percent:.0f}% remaining, unplugged).")

    def _emit_system_alert(self, message):
        self.add_message("System", message)
        if self.listener is not None and not self.listener.stop.is_set() and self.voice.isChecked():
            self.listener.announcements.put(message)
        try:
            send_notification(message)
        except Exception:
            pass

    def show_settings(self):
        interruption = self.assistant.interruption
        dialog = SettingsDialog(
            self.assistant.preferences,
            self,
            interruption=interruption.route is not None,
            ollama_enabled=getattr(self.assistant, "ollama", None) is not None,
        )
        dialog.exec()
        action = dialog.audio_action
        dialog.deleteLater()
        self.apply_always_on_top()
        if action == "disable":
            interruption.disable()
            if self.listener is not None:
                self.listener.stop_speaking()
        elif action == "check":
            if self.job is None:
                self.start_job("", None, action="sound_check")
            else:
                self.add_message("System", "Wait for the current turn to finish before running the sound check.")
        elif action == "build_model":
            if self.job is None:
                self.start_job("", None, action="build_model")
            else:
                self.add_message("System", "Wait for the current turn to finish before building the custom model.")

    def show_recaps(self):
        dialog = RecapsDialog(self.assistant.recaps, self)
        dialog.exec()
        action = dialog.action
        dialog.deleteLater()
        if action is None:
            return
        if self.job is not None:
            self.add_message("System", "Wait for the current turn to finish before switching conversations.")
        elif action[0] == "draft":
            self.start_job("", None, action="draft_recap")
        else:
            self.send_message(f"Resume {action[1]}")

    def review_recap(self, text):
        if self.closing:
            return
        self.reviewing_recap = True
        dialog = RecapEditor(self.assistant.recaps, self, text)
        dialog.exec()
        dialog.deleteLater()
        self.reviewing_recap = False
        self.start_background_work()

    def explain_copied_text(self):
        self.send_message(COPY_COMMAND.capitalize())

    def show_reminders(self):
        if self.reminders_dialog is None:
            dialog = RemindersDialog(self.assistant, self)
            dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            dialog.finished.connect(self.reminders_closed)
            self.reminders_dialog = dialog
            dialog.open()

    def reminders_closed(self):
        self.reminders_dialog = None

    def check_reminders(self):
        if self.closing:
            return
        try:
            due = self.assistant.reminders.take_due()
        except AssistantError as error:
            if not self.reminders_error:
                self.add_message("System", str(error))
            self.reminders_error = True
            return
        self.reminders_error = False
        for item in due:
            self.add_message("System", f"Reminder due · {item.label}")
            self.announcements.put(f"Reminder. {item.label}")
        if due:
            notification = due[0].label if len(due) == 1 else f"{len(due)} reminders are due. Open Theia to see them."
            Thread(target=send_notification, args=(notification,), daemon=True).start()
            if self.listener is not None:
                self.listener.announcement_ready()
            else:
                self.start_background_work()
        if self.reminders_dialog is not None:
            self.reminders_dialog.refresh()

    def choose_attachment(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Attach a local file",
            "",
            "Supported files (*.pdf *.txt *.md *.markdown *.csv *.json *.py *.js *.ts *.html *.xml *.yaml *.yml *.toml *.ini *.log *.rst *.sh *.sql *.png *.jpg *.jpeg *.webp);;All files (*)",
        )
        if path:
            self.change_attachment(path)

    def dragEnterEvent(self, event):
        urls = event.mimeData().urls()
        if self.job is None and len(urls) == 1 and urls[0].isLocalFile():
            event.acceptProposedAction()

    def dropEvent(self, event):
        urls = event.mimeData().urls()
        if self.job is None and len(urls) == 1 and urls[0].isLocalFile():
            self.change_attachment(urls[0].toLocalFile())
            event.acceptProposedAction()

    def change_attachment(self, path):
        if self.job is None:
            self.start_job("", None, attachment=path)

    def detach_file(self):
        self.change_attachment("")

    def show_attachment(self, name):
        if not self.closing:
            self.file_label.setText(self.file_label.fontMetrics().elidedText(name, Qt.TextElideMode.ElideMiddle, 220))
            self.file_label.setToolTip(f"Attached: {name}" if name else "")
            self.remove_file.setVisible(bool(name))
            if name:
                self.entry.setPlaceholderText(f"Ask about {name} (or click Send to summarize)…")
                self.add_message("System", f"Attached {name}. Type your prompt and press Send, or press Send alone to summarize.")
                self.entry.setFocus()
            else:
                self.entry.setPlaceholderText(f"Ask or command {NAME}…")

    def add_message(self, sender, text):
        if self.closing:
            return
        colors = {"You": "#5eead4", NAME: "#a78bfa", "System": "#fbbf24"}
        sender_color = colors.get(sender, "#94a3b8")
        safe_text = escape(text).replace("\n", "<br>")
        self.transcript.append(
            f'<p style="margin:6px 0 12px; line-height:145%">'
            f'<span style="color:{sender_color}; font-size:11px; font-weight:700; letter-spacing:0.6px">{escape(sender)}</span>'
            f'<br>{safe_text}</p>'
        )
        scroll = self.transcript.verticalScrollBar()
        scroll.setValue(scroll.maximum())

    def show_voice_text(self, label, text):
        self.heard_label.setText(label)
        if self.heard_text.toPlainText() != text:
            self.heard_text.setPlainText(text)
            scroll = self.heard_text.verticalScrollBar()
            scroll.setValue(scroll.maximum())

    def show_interim(self, take, text):
        if not self.closing and take.active:
            self.show_voice_text("Hearing you", text)

    def add_voice_transcript(self, text):
        if self.closing:
            return
        self.last_heard = text
        self.edit_heard.setEnabled(True)
        self.show_voice_text("Last heard", text)
        self.add_message("You", text)

    def correct_transcript(self):
        if self.last_heard:
            self.correcting = True
            self.cancel_edit.show()
            self.entry.setText(self.last_heard)
            self.entry.setFocus()

    def cancel_correction(self):
        self.correcting = False
        self.cancel_edit.hide()
        self.entry.clear()

    def submit(self):
        message = self.entry.text().strip()
        if self.job is not None:
            if self.job.attachment and message:
                corrected = self.correcting
                self.cancel_correction()
                self.queued_prompt = (message, corrected)
            return
        if not message:
            if getattr(self.assistant, "document", None) is not None:
                message = "Summarize the attached file."
            else:
                return
        corrected = self.correcting
        self.cancel_correction()
        self.send_message(message, corrected=corrected)

    def send_message(self, message, *, corrected=False):
        if self.job is None:
            doc = getattr(self.assistant, "document", None)
            shown = f"{message}\n[File: {doc.name}]" if doc is not None else message
            self.add_message("You", shown)
            self.start_job(message, None, corrected=corrected)

    def microphone(self):
        if self.job is None:
            self.start_job("", Event())
        elif self.job.stop is not None:
            self.job.stop.set()
            self.mic.setEnabled(False)

    def preview_voice(self):
        if self.job is None:
            self.start_job("", None, preview=True)

    def stop_speaking(self):
        if self.stop_voice.isEnabled():
            job = self.job or self.listener
            if job is not None:
                job.stop_speaking()
            self.stop_voice.setEnabled(False)
            self.stop_voice.setVisible(False)

    def start_job(self, message, stop, *, preview=False, corrected=False, attachment=None, action=None):
        if self.listener is not None:
            self.listener.abort()
        self.job = Job(
            self.assistant, message, stop, self.voice.isChecked(),
            preview=preview, preview_decoder=self.preview_decoder,
            corrected=corrected, attachment=attachment, action=action,
        )
        self.job.signals.message.connect(self.add_message)
        self.job.signals.heard.connect(self.add_voice_transcript)
        self.job.signals.level.connect(self.core.set_level)
        self.job.signals.attached.connect(self.show_attachment)
        self.job.signals.recap.connect(self.review_recap)
        self.job.signals.action.connect(self.apply_reply_action)
        self.job.signals.status.connect(self.set_status)
        self.job.signals.finished.connect(self.finish_job)
        self.set_busy(True)
        status = "Recording" if stop is not None else "Thinking"
        if preview or action == "announce_reminder":
            status = "Speaking"
        elif attachment:
            status = "Loading file"
        self.set_status(status)
        self.pool.start(self.job)

    def set_busy(self, busy):
        for button in (self.send, self.preview, self.attach_button, self.remove_file, self.explain_copy):
            button.setEnabled(not busy)

    def set_status(self, status):
        if self.closing:
            return
        idle = status in ("Ready", "Waiting for wake phrase", FOLLOW_UP_STATUS)
        if status == "Recording" and self.preview_decoder is not None:
            self.show_voice_text("Hearing you", "")
        elif idle or status == "Stopping listener":
            self.show_voice_text("Last heard", self.last_heard)
        elif status == "Transcribing" and self.heard_label.text() == "Hearing you":
            self.heard_label.setText("Finishing transcript…")
        unavailable = self.assistant.voice_unavailable_reason
        self.voice_caption.setText("Mic offline" if unavailable else "")
        self.voice_caption.setVisible(bool(unavailable))
        self.voice_caption.setToolTip(unavailable)
        self.core.active = status != "Ready"
        self.status.setText(status)
        self.status.setProperty("active", status != "Ready")
        self.status.style().polish(self.status)
        can_stop = status == "Speaking" or status.startswith("Sound check ·")
        self.stop_voice.setEnabled(can_stop)
        self.stop_voice.setVisible(can_stop)
        recording = status == "Recording"
        self.mic.setEnabled(recording or (idle and not unavailable))
        self.mic.setToolTip(unavailable or "Start recording a command. Click again to finish early.")
        self.mic.setText("Stop" if recording else "Record")
        self.mic.setProperty("recording", recording)
        self.mic.style().polish(self.mic)

    def finish_job(self):
        was_attachment_job = self.job is not None and bool(self.job.attachment)
        self.job = None
        if self.closing:
            self.close()
            return
        self.set_busy(False)
        self.set_status("Ready")
        if self.queued_prompt is not None:
            queued_msg, queued_corr = self.queued_prompt
            self.queued_prompt = None
            if not was_attachment_job or getattr(self.assistant, "document", None) is not None:
                self.send_message(queued_msg, corrected=queued_corr)
                return
        self.start_background_work()

    def toggle_listening(self, enabled):
        if enabled:
            self.voice.setChecked(True)
            self.start_background_work()
        elif self.listener is not None:
            self.listener.abort()
            if self.job is None:
                self.set_status("Stopping listener")

    def update_listener_voice(self, enabled):
        if self.listener is not None:
            self.listener.voice = enabled

    def start_background_work(self):
        if self.job is not None or self.listener is not None or self.closing:
            return
        try:
            announcement = self.announcements.get_nowait()
        except Empty:
            pass
        else:
            self.start_job(announcement, None, action="announce_reminder")
            return
        if not self.hands_free.isChecked() or self.reviewing_recap:
            return
        self.listener = WakeJob(self.assistant, self.voice.isChecked(), self.preview_decoder, self.announcements)
        self.listener.signals.status.connect(self.listener_status)
        self.listener.signals.message.connect(self.listener_message)
        self.listener.signals.heard.connect(self.listener_heard)
        self.listener.signals.level.connect(self.listener_level)
        self.listener.signals.action.connect(self.apply_reply_action)
        self.listener.signals.failed.connect(self.listener_failed)
        self.listener.signals.finished.connect(self.finish_listening)
        self.set_status("Waiting for wake phrase")
        self.pool.start(self.listener)

    def listener_status(self, status):
        if self.listener is not None and not self.listener.stop.is_set():
            self.set_status(status)

    def listener_message(self, sender, text):
        if self.listener is not None and not self.listener.stop.is_set():
            self.add_message(sender, text)

    def listener_heard(self, text):
        if self.listener is not None and not self.listener.stop.is_set():
            self.add_voice_transcript(text)

    def listener_level(self, level):
        if self.listener is not None and not self.listener.stop.is_set():
            self.core.set_level(level)

    def listener_failed(self, message):
        if self.listener is not None and not self.listener.stop.is_set():
            self.add_message("System", message)
            self.hands_free.setChecked(False)

    def finish_listening(self):
        self.listener = None
        if self.closing and self.job is None:
            self.close()
        elif self.job is None:
            self.set_status("Ready")
            self.start_background_work()

    def closeEvent(self, event):
        prefs = getattr(self.assistant, "preferences", None)
        if (
            not self.force_quit
            and not self.closing
            and prefs is not None
            and prefs.get("minimize_to_tray")
            and self.tray is not None
            and self.tray.isVisible()
        ):
            self.hide()
            event.ignore()
            return
        if self.job is not None or self.listener is not None:
            self.closing = True
            self.monitor.stop()
            self.hands_free.setChecked(False)
            if self.listener is not None:
                self.listener.abort()
            if self.job is not None:
                self.job.abort()
            self.status.setText("Closing…")
            self.centralWidget().setEnabled(False)
            event.ignore()
            return
        if self.trigger_server is not None:
            self.trigger_server.stop()
            self.trigger_server = None
        if self.tray is not None:
            self.tray.hide()
        super().closeEvent(event)


def style_application(app):
    app.setApplicationName(NAME)
    app.setStyle("Fusion")
    palette = app.palette()
    palette.setColor(QPalette.ColorRole.Base, QColor("#20243a"))
    palette.setColor(QPalette.ColorRole.Text, QColor("#e9e9f5"))
    palette.setColor(QPalette.ColorRole.Highlight, QColor("#a593f5"))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor("#17112d"))
    app.setPalette(palette)
    font_id = QFontDatabase.addApplicationFont(str(Path(__file__).parent / "assets" / "Inter.ttf"))
    families = QFontDatabase.applicationFontFamilies(font_id) if font_id >= 0 else []
    if families:
        app.setFont(QFont(families[0]))
    app.setStyleSheet(STYLE)


def run():
    app = QApplication([])
    style_application(app)
    window = Window(Assistant())
    window.show()
    return app.exec()
