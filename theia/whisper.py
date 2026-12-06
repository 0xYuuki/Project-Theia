import os
import re
import shutil
import subprocess
import wave
from array import array
from io import BytesIO
from pathlib import Path

from theia import NAME
from theia.errors import AssistantError, NoSpeechDetected, TranscriptionTimeout
from theia.process import run_process


ROOT = Path(__file__).resolve().parents[1]
LOCAL_INSTALL = ROOT / ".whisper-cpp"
ACCURATE_MODEL = "ggml-small.en-q5_1.bin"
FAST_MODEL = "ggml-base.en.bin"
COMMAND_TERMS = (
    "Theia, CPU, RAM, memory, disk, battery, uptime, volume, mute, unmute, "
    "notes, reminder, timer, remember, forget, cancel, Firefox, terminal, calculator, editor, settings."
)
HALLUCINATION_TAGS = re.compile(r"^(?:\[[^\]]*\]|\([^)]*\)|\*[^*]*\*|\s)+$")
HALLUCINATION_PHRASES = {
    "thanks for watching",
    "thank you for watching",
    "please subscribe",
    "like and subscribe",
}


def is_hallucination(text):
    clean = " ".join((text or "").split()).strip()
    if not clean or not re.search(r"[a-zA-Z0-9]", clean):
        return True
    if HALLUCINATION_TAGS.fullmatch(clean):
        return True
    normalized = clean.casefold().rstrip(".!?, ")
    if normalized in HALLUCINATION_PHRASES or normalized.startswith("subtitles by "):
        return True
    return False


def is_silent_wav(wav):
    try:
        with wave.open(BytesIO(wav), "rb") as audio:
            if audio.getsampwidth() != 2:
                return False
            samples = array("h", audio.readframes(audio.getnframes()))
    except (EOFError, ValueError, wave.Error):
        return False
    # Reject essentially flat audio before a vocabulary prompt can invent speech.
    return max(samples, default=0) - min(samples, default=0) <= 16


class WhisperTranscriber:
    def __init__(self, settings):
        local_cli = LOCAL_INSTALL / "build" / "bin" / "whisper-cli"
        configured_cli = (settings.get("WHISPER_CLI") or "").strip()
        self.executable = (
            configured_cli
            or shutil.which(str(local_cli))
            or shutil.which("whisper-cli")
        )
        self.gpu_executable = None
        if not configured_cli:
            self.gpu_executable = shutil.which(str(LOCAL_INSTALL / "build-vulkan" / "bin" / "whisper-cli"))
        self.vulkan_device = settings.get("WHISPER_VULKAN_DEVICE")
        models = LOCAL_INSTALL / "models"
        accurate_model = models / ACCURATE_MODEL
        fast_model = models / FAST_MODEL
        configured_model = (settings.get("WHISPER_MODEL_PATH") or "").strip()
        default_model = accurate_model if accurate_model.is_file() else fast_model
        self.model = Path(configured_model or default_model).expanduser()
        if not self.model.is_absolute():
            self.model = ROOT / self.model
        self.preview_model = fast_model if not configured_model and fast_model.is_file() else self.model

    @property
    def unavailable_reason(self):
        if not self.executable or not shutil.which(os.path.expanduser(self.executable)):
            return f"Set up whisper.cpp as described in the README and restart {NAME}."
        if not self.model.is_file():
            return f"Install the Whisper model as described in the README and restart {NAME}."
        return ""

    def transcribe(self, wav, *, prompt="", timeout=45, preview=False, cancel=None, command_terms=True):
        if reason := self.unavailable_reason:
            raise AssistantError(reason)
        if is_silent_wav(wav):
            raise NoSpeechDetected("No speech was detected. Try again.")
        model = self.preview_model if preview else self.model
        args = [
            "--model", str(model), "--file", "-", "--output-txt", "--output-file", "-", "--no-prints",
        ]
        vocabulary = " ".join(filter(None, (prompt, COMMAND_TERMS if command_terms else "")))
        if vocabulary:
            args.extend(("--prompt", vocabulary))
        env = {key: value for key, value in os.environ.items() if key != "OPENAI_API_KEY"}
        result = None
        if self.gpu_executable and not preview:
            gpu_env = dict(env)
            if self.vulkan_device:
                gpu_env["GGML_VK_VISIBLE_DEVICES"] = self.vulkan_device
            try:
                result = run_process(
                    [self.gpu_executable, *args], input=wav, env=gpu_env, cancel=cancel,
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=min(timeout, 18),
                )
            except (OSError, subprocess.SubprocessError):
                self.gpu_executable = None  # Keep the CPU fallback for this session.
        if result is None:
            result = self.transcribe_on_cpu(args, wav, env, timeout, cancel)
        text = " ".join(result.stdout.decode("utf-8", errors="replace").split())
        if is_hallucination(text):
            raise NoSpeechDetected("No speech was detected. Try again.")
        return text

    def transcribe_on_cpu(self, args, wav, env, timeout, cancel):
        try:
            return run_process(
                [os.path.expanduser(self.executable), *args, "--no-gpu"], input=wav, env=env,
                cancel=cancel, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout,
            )
        except subprocess.TimeoutExpired as error:
            raise TranscriptionTimeout("Offline transcription took too long. Try a shorter recording.") from error
        except (OSError, subprocess.CalledProcessError) as error:
            raise AssistantError("Offline transcription failed. Check the whisper.cpp installation and model.") from error
