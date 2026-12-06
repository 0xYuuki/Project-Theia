from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMessageBox, QPlainTextEdit, QPushButton, QVBoxLayout,
)

from theia.audio import available_voices
from theia.errors import AssistantError
from theia.preferences import DEFAULTS
from theia.reminders import format_due


class SettingsDialog(QDialog):
    def __init__(self, preferences, parent, *, interruption=False, ollama_enabled=False):
        super().__init__(parent)
        self.setWindowTitle("Theia settings")
        self.setMinimumWidth(380)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        layout.addLayout(form)
        self.error = QLabel()
        self.error.setWordWrap(True)
        self.preferences = preferences
        self.fields = {}
        self.audio_action = None

        for name, label, choices in (
            ("time_format", "Time format", {12: "12-hour", 24: "24-hour"}),
            ("answer_length", "Answer length", {"default": "Default", "short": "Short"}),
            ("speaking_speed", "Speaking speed", {"normal": "Normal", "slower": "Slower", "faster": "Faster"}),
        ):
            row = QHBoxLayout()
            combo = QComboBox()
            self.fields[name] = combo
            combo.setProperty("preference", name)
            combo.setAccessibleName(label)
            for value, caption in choices.items():
                combo.addItem(caption, value)
            combo.setCurrentIndex(combo.findData(preferences.get(name)))
            combo.activated.connect(self.change_value)
            reset = QPushButton("Reset")
            reset.setProperty("preference", name)
            reset.setAccessibleName(f"Reset {label.casefold()}")
            reset.clicked.connect(self.reset_value)
            row.addWidget(combo, 1)
            row.addWidget(reset)
            form.addRow(label, row)
        voice_combo = QComboBox()
        self.fields["voice_model"] = voice_combo
        voice_combo.setProperty("preference", "voice_model")
        voice_combo.setAccessibleName("Voice model")
        voice_combo.addItem("Default", "default")
        for voice in available_voices():
            voice_combo.addItem(voice, voice)
        current_voice = preferences.get("voice_model") or "default"
        if voice_combo.findData(current_voice) < 0:
            voice_combo.addItem(current_voice, current_voice)
        voice_combo.setCurrentIndex(voice_combo.findData(current_voice))
        voice_combo.activated.connect(self.change_value)
        form.addRow("Voice model", voice_combo)
        for name, caption in (
            ("speak_by_default", "Speak replies on launch"),
            ("hands_free_startup", "Start hands-free listening on launch"),
            ("sound_chimes", "Audio chimes on wake and finish"),
            ("streaming_speech", "Stream spoken AI replies"),
            ("minimize_to_tray", "Minimize to system tray on close"),
            ("online_skills", "Online weather & web lookup"),
            ("clipboard_history", "Keep recent clipboard history (in memory)"),
            ("system_alerts", "Low battery & high disk alerts"),
            ("briefing_on_launch", "Daily briefing on launch"),
            ("always_on_top", "Keep window always on top"),
        ):
            toggle = QCheckBox(caption)
            toggle.setChecked(bool(preferences.get(name)))
            toggle.setProperty("preference", name)
            toggle.toggled.connect(self.toggle_value)
            layout.addWidget(toggle)
        layout.addWidget(self.error)
        if ollama_enabled:
            persona_status = (
                "Custom AI persona: theia:latest active"
                if preferences.get("ollama_persona") == "theia"
                else "Custom AI persona: using base model"
            )
            layout.addWidget(QLabel(persona_status))
            build_btn = QPushButton("Build Theia AI persona (Ollama)")
            build_btn.clicked.connect(self.build_model)
            layout.addWidget(build_btn)
        audio = QLabel("Spoken interruption is on for this session." if interruption else "Spoken interruption is off.")
        layout.addWidget(audio)
        check = QPushButton("Run interruption sound check")
        check.clicked.connect(self.sound_check)
        layout.addWidget(check)
        if interruption:
            disable = QPushButton("Turn off spoken interruption")
            disable.clicked.connect(self.disable_interruption)
            layout.addWidget(disable)
        close_button = QPushButton("Done")
        close_button.clicked.connect(self.accept)
        layout.addWidget(close_button, alignment=Qt.AlignmentFlag.AlignRight)

    def sound_check(self):
        self.audio_action = "check"
        self.accept()

    def build_model(self):
        self.audio_action = "build_model"
        self.accept()

    def disable_interruption(self):
        self.audio_action = "disable"
        self.accept()

    def toggle_value(self, checked):
        field = self.sender()
        self.save(field.property("preference"), bool(checked))

    def change_value(self, index):
        field = self.sender()
        self.save(field.property("preference"), field.itemData(index))

    def reset_value(self):
        name = self.sender().property("preference")
        self.save(name, DEFAULTS[name])

    def save(self, name, value):
        try:
            self.preferences.set(name, value)
        except AssistantError as error:
            self.error.setText(str(error))
        else:
            self.error.clear()
        if name in self.fields:
            field = self.fields[name]
            field.setCurrentIndex(field.findData(self.preferences.get(name)))


class RemindersDialog(QDialog):
    def __init__(self, assistant, parent):
        super().__init__(parent)
        self.setWindowTitle("Theia reminders")
        self.setMinimumSize(410, 290)
        self.assistant = assistant
        self.snapshot = None
        layout = QVBoxLayout(self)
        self.items = QListWidget()
        self.items.setAccessibleName("Pending reminders")
        layout.addWidget(self.items)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        actions.addStretch()
        self.cancel_item = QPushButton("Cancel selected")
        self.cancel_item.setEnabled(False)
        self.cancel_item.clicked.connect(self.cancel_selected)
        self.items.currentItemChanged.connect(self.selection_changed)
        actions.addWidget(self.cancel_item)
        done = QPushButton("Done")
        done.clicked.connect(self.accept)
        actions.addWidget(done)
        layout.addLayout(actions)
        self.refresh()

    def selection_changed(self, current, previous):
        self.cancel_item.setEnabled(current is not None)

    def refresh(self):
        try:
            items = self.assistant.reminders.pending()
        except AssistantError as error:
            self.status.setText(str(error))
            return
        time_format = self.assistant.preferences.time_format
        if self.snapshot != (items, time_format):
            self.snapshot = (items, time_format)
            selected = self.items.currentItem()
            selected_id = selected.data(Qt.ItemDataRole.UserRole) if selected else None
            self.items.clear()
            for item in items:
                row = QListWidgetItem(f"{item.label}   ·   {format_due(item.due, time_format)}")
                row.setData(Qt.ItemDataRole.UserRole, item.id)
                self.items.addItem(row)
                if item.id == selected_id:
                    self.items.setCurrentItem(row)
        self.status.setText("" if items else "No pending timers or reminders.")

    def cancel_selected(self):
        if item := self.items.currentItem():
            try:
                self.assistant.reminders.cancel(item.data(Qt.ItemDataRole.UserRole))
            except AssistantError as error:
                self.status.setText(str(error))
            else:
                self.refresh()


class RecapEditor(QDialog):
    def __init__(self, store, parent, text, *, title=""):
        super().__init__(parent)
        self.setWindowTitle("Review conversation recap")
        self.setMinimumSize(460, 350)
        self.store = store
        self.previous_title = title or None
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.title = QLineEdit(title)
        self.title.setMaxLength(100)
        form.addRow("Title", self.title)
        layout.addLayout(form)
        self.text = QPlainTextEdit(text)
        self.text.setAccessibleName("Conversation recap")
        layout.addWidget(self.text, 1)
        self.error = QLabel()
        self.error.setWordWrap(True)
        layout.addWidget(self.error)
        actions = QHBoxLayout()
        actions.addStretch()
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        save = QPushButton("Save recap")
        save.clicked.connect(self.save)
        actions.addWidget(save)
        layout.addLayout(actions)

    def save(self):
        try:
            self.store.save(self.title.text(), self.text.toPlainText(), previous_title=self.previous_title)
        except AssistantError as error:
            self.error.setText(str(error))
        else:
            self.accept()


class RecapsDialog(QDialog):
    def __init__(self, store, parent):
        super().__init__(parent)
        self.setWindowTitle("Saved conversations")
        self.setMinimumSize(450, 330)
        self.store = store
        self.action = None
        layout = QVBoxLayout(self)
        self.items = QListWidget()
        self.items.setAccessibleName("Saved conversations")
        self.items.itemDoubleClicked.connect(self.edit)
        self.items.currentItemChanged.connect(self.selection_changed)
        layout.addWidget(self.items, 1)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        self.selection_buttons = []
        for label, handler in (
            ("Save recap", self.new_recap), ("Open or rename", self.edit),
            ("Resume", self.resume), ("Delete", self.delete),
        ):
            button = QPushButton(label)
            button.clicked.connect(handler)
            actions.addWidget(button)
            if handler != self.new_recap:
                self.selection_buttons.append(button)
        layout.addLayout(actions)
        self.refresh()

    def selection_changed(self, current, previous=None):
        for button in self.selection_buttons:
            button.setEnabled(current is not None)

    def refresh(self):
        try:
            records = self.store.list()
        except AssistantError as error:
            self.status.setText(str(error))
            return
        self.items.clear()
        for recap in records:
            item = QListWidgetItem(recap.title)
            item.setData(Qt.ItemDataRole.UserRole, recap.text)
            self.items.addItem(item)
        self.selection_changed(None)
        self.status.setText("" if records else "No saved conversations yet.")

    def new_recap(self):
        self.action = ("draft", "")
        self.accept()

    def edit(self):
        if item := self.items.currentItem():
            dialog = RecapEditor(self.store, self, item.data(Qt.ItemDataRole.UserRole), title=item.text())
            dialog.exec()
            dialog.deleteLater()
            self.refresh()

    def resume(self):
        if item := self.items.currentItem():
            self.action = ("resume", item.text())
            self.accept()

    def delete(self):
        item = self.items.currentItem()
        if item is None:
            return
        if QMessageBox.question(self, "Delete saved conversation?", "Delete the selected recap?") != QMessageBox.StandardButton.Yes:
            return
        try:
            self.store.delete(item.text())
        except AssistantError as error:
            self.status.setText(str(error))
        else:
            self.refresh()


class CommandPaletteDialog(QDialog):
    DEFAULT_COMMANDS = (
        ("Daily briefing", "daily briefing"),
        ("Show my tasks", "show my tasks"),
        ("Add task…", "add task "),
        ("Take a note…", "take a note: "),
        ("Read my notes", "read my notes"),
        ("Start pomodoro (25 min)", "start pomodoro"),
        ("Take a 5-minute break", "take a break"),
        ("Focus stats", "focus stats"),
        ("Start stopwatch", "start stopwatch"),
        ("Stopwatch lap", "lap"),
        ("Stop stopwatch", "stop stopwatch"),
        ("Check CPU, RAM & disk / processes", "top processes"),
        ("Check Wi-Fi", "check wifi"),
        ("Check local services", "check services"),
        ("Toggle dark mode", "toggle dark mode"),
        ("Lock screen", "lock screen"),
        ("Take screenshot", "take screenshot"),
        ("Pin / unpin window on top", "pin window"),
        ("Generate UUID", "generate uuid"),
        ("Generate password", "generate password"),
        ("Save speech to WAV…", "save speech: "),
        ("List bookmarks", "list bookmarks"),
        ("List routines", "list routines"),
        ("List Piper voices", "list voices"),
        ("Clipboard word count", "clipboard word count"),
        ("Format JSON in clipboard", "format json in clipboard"),
        ("Clean URL in clipboard", "clean url in clipboard"),
        ("Export chat transcript", "export chat"),
        ("Undo last action", "undo"),
    )

    def __init__(self, assistant, parent):
        super().__init__(parent)
        self.setWindowTitle("Command palette")
        self.setMinimumSize(460, 360)
        self.selected_command = ""
        self._entries = []

        layout = QVBoxLayout(self)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Filter commands, bookmarks, and routines…")
        self.search.setAccessibleName("Filter commands")
        self.search.textChanged.connect(self.populate)
        self.search.returnPressed.connect(self.accept_selected)
        layout.addWidget(self.search)

        self.results = QListWidget()
        self.results.setAccessibleName("Matching commands")
        self.results.itemDoubleClicked.connect(lambda _item: self.accept_selected())
        layout.addWidget(self.results, 1)

        actions = QHBoxLayout()
        actions.addStretch()
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        run_btn = QPushButton("Select")
        run_btn.clicked.connect(self.accept_selected)
        actions.addWidget(cancel_btn)
        actions.addWidget(run_btn)
        layout.addLayout(actions)

        self._entries.extend(self.DEFAULT_COMMANDS)
        bookmarks = getattr(assistant, "bookmarks", None)
        if bookmarks is not None:
            for key in bookmarks.list():
                self._entries.append((f"Bookmark: {key}", f"open {key}"))
        routines = getattr(assistant, "routines", None)
        if routines is not None:
            for routine in routines.list():
                self._entries.append((f"Routine: {routine.trigger}", routine.trigger))

        self.populate("")
        self.search.setFocus()

    def populate(self, query):
        needle = " ".join(query.casefold().split())
        self.results.clear()
        for label, cmd in self._entries:
            if not needle or needle in label.casefold() or needle in cmd.casefold():
                item = QListWidgetItem(f"{label}  —  {cmd}")
                item.setData(Qt.ItemDataRole.UserRole, cmd)
                self.results.addItem(item)
        if self.results.count() > 0:
            self.results.setCurrentRow(0)

    def accept_selected(self):
        item = self.results.currentItem()
        if item is not None:
            self.selected_command = item.data(Qt.ItemDataRole.UserRole) or ""
            self.accept()
