import io
import math
import os
import queue
import re
import shutil
import subprocess
import time
import wave
from array import array
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from functools import cache
from pathlib import Path

from PySide6.QtGui import QTextDocument

from theia.errors import AssistantError, NoSpeechDetected, OperationCancelled
from theia.process import run_process


VOICES_DIR = Path(__file__).resolve().parents[1] / ".piper-voices"
DEFAULT_VOICE_NAME = "en_US-kristin-medium"
VOICE_MODEL = VOICES_DIR / f"{DEFAULT_VOICE_NAME}.onnx"
FRAME_MS = 20
LEAD_FRAMES = 15
MAX_CLIP_FRAMES = 750


def frame_level(frame):
    if not frame or len(frame) < 2:
        return 0.0
    samples = array("h", frame[: len(frame) - (len(frame) % 2)])
    if not samples:
        return 0.0
    rms = math.sqrt(sum(s * s for s in samples) / len(samples))
    return min(1.0, rms / 6000.0)


def record(stop, seconds=12, *, snapshot=None, level_callback=None):
    wav = listen_for_speech(stop, start_timeout=6, snapshot=snapshot, duration=seconds, level_callback=level_callback)
    if wav is None:
        raise NoSpeechDetected("No speech was detected. Try again.")
    return wav


def listen_for_speech(stop, *, start_timeout=None, snapshot=None, duration=None, level_callback=None):
    try:
        import sounddevice as sd
        import webrtcvad
    except (ImportError, OSError) as error:
        raise AssistantError("Voice recording needs the project requirements and PortAudio.") from error

    frames = queue.Queue(maxsize=100)

    def capture(data, frame_count, time_info, status):
        try:
            frames.put_nowait(bytes(data))
        except queue.Full:
            pass

    try:
        default_rate = int(sd.query_devices(kind="input")["default_samplerate"])
        rate = default_rate if default_rate in (8000, 16000, 32000, 48000) else 16000
        with sd.RawInputStream(
            samplerate=rate, channels=1, dtype="int16",
            blocksize=rate * FRAME_MS // 1000, callback=capture,
        ) as stream:
            return collect_speech(
                frames, stream, webrtcvad.Vad(2), rate, stop, start_timeout,
                snapshot, duration=duration, level_callback=level_callback,
            )
    except (sd.PortAudioError, ValueError, KeyError, TypeError) as error:
        raise AssistantError("Couldn't open the microphone. Check Fedora Sound settings.") from error


def collect_speech(frames, stream, vad, rate, stop, start_timeout, snapshot=None, *, duration=None, level_callback=None):
    started = time.monotonic()
    deadline = None if start_timeout is None else started + start_timeout
    end = None if duration is None else started + duration
    end_silence_frames = 1000 // FRAME_MS
    lead = deque(maxlen=LEAD_FRAMES)
    clip = []
    silence = 0

    def finish():
        trim = max(0, silence - 10)
        return encode_wav(b"".join(clip[:-trim] if trim else clip), rate)

    while not stop.is_set():
        now = time.monotonic()
        if end is not None and now >= end:
            break
        if not clip and deadline is not None and now >= deadline:
            return None
        try:
            frame = frames.get(timeout=0.1)
        except queue.Empty:
            if not stream.active:
                raise AssistantError("The microphone disconnected.")
            continue

        expected_frame_bytes = rate * FRAME_MS // 1000 * 2
        if level_callback is not None:
            level_callback(frame_level(frame))
        try:
            voiced = vad.is_speech(frame, rate) if len(frame) == expected_frame_bytes else False
        except Exception:
            voiced = False
        if clip:
            clip.append(frame)
            silence = 0 if voiced else silence + 1
            if silence >= end_silence_frames or len(clip) >= MAX_CLIP_FRAMES:
                return finish()
            if snapshot is not None and voiced:
                snapshot(clip, len(clip) * len(frame), rate)
        else:
            lead.append((frame, voiced))
            if voiced and sum(is_voiced for _, is_voiced in lead) >= 5:
                clip = [part for part, _ in lead]
    if end is not None and clip:
        return finish()
    return None


def encode_wav(pcm, rate):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        wav.writeframes(pcm)
    return buffer.getvalue()


def available_voices(voices_dir=VOICES_DIR):
    if not Path(voices_dir).is_dir():
        return []
    voices = []
    for path in sorted(Path(voices_dir).glob("*.onnx")):
        if path.with_suffix(".onnx.json").is_file():
            voices.append(path.stem)
    return voices


@cache
def load_voice(voice_name=None):
    target = VOICES_DIR / f"{voice_name}.onnx" if voice_name else VOICE_MODEL
    if not target.is_file() or not target.with_suffix(".onnx.json").is_file():
        target = VOICE_MODEL
    if not target.is_file() or not target.with_suffix(".onnx.json").is_file():
        raise AssistantError("Download the Piper voice from the setup instructions in the README.")
    try:
        from piper import PiperVoice
    except (ImportError, OSError) as error:
        raise AssistantError("Install the project requirements to use Theia's voice.") from error
    try:
        return PiperVoice.load(target)
    except (OSError, ValueError, RuntimeError) as error:
        raise AssistantError("Couldn't load the Piper voice. Try downloading the voice model again.") from error


def synthesize_speech(message, *, length_scale=None, voice_name=None):
    voice = load_voice(voice_name)
    synthesis_config = None
    if length_scale is not None:
        from piper import SynthesisConfig

        synthesis_config = SynthesisConfig(length_scale=length_scale)
    audio = io.BytesIO()
    with wave.open(audio, "wb") as wav:
        voice.synthesize_wav(message, wav, syn_config=synthesis_config)
    return audio.getvalue()


def render_speech(message, *, length_scale=None, voice_name=None):
    document = QTextDocument()
    document.setLayoutEnabled(False)
    features = QTextDocument.MarkdownFeature
    document.setMarkdown(message, features.MarkdownDialectGitHub | features.MarkdownNoHTML)
    spoken_text = document.toPlainText().replace("\ufffc", " ").strip()
    if not spoken_text:
        return b""
    if voice_name is None:
        return synthesize_speech(spoken_text, length_scale=length_scale)
    return synthesize_speech(spoken_text, length_scale=length_scale, voice_name=voice_name)


def target_args(target):
    return ["--target", target, "-P", '{"node.dont-fallback":true,"node.dont-reconnect":true}']


def play_audio(audio, *, cancel=None, target=None):
    executable = shutil.which("pw-play")
    if not executable:
        raise AssistantError("Install pipewire-utils to use spoken replies.")
    args = [executable]
    if target is not None:
        args.extend(target_args(target))
    env = {key: value for key, value in os.environ.items() if key != "OPENAI_API_KEY"}
    try:
        run_process(
            [*args, "-"], input=audio, env=env, cancel=cancel,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise AssistantError("Speech playback failed. Check your audio output.") from error


def speak(message, *, cancel=None, length_scale=None, voice_name=None):
    if cancel is not None and cancel.is_set():
        raise OperationCancelled
    if voice_name is None:
        audio = render_speech(message, length_scale=length_scale)
    else:
        audio = render_speech(message, length_scale=length_scale, voice_name=voice_name)
    if audio:
        play_audio(audio, cancel=cancel)


@cache
def render_chime(kind):
    tones = {
        "wake": ((587.33, 0.06), (880.0, 0.09)),
        "done": ((783.99, 0.06), (523.25, 0.08)),
        "error": ((329.63, 0.08), (246.94, 0.10)),
    }.get(kind, ((660.0, 0.07),))
    rate = 16000
    samples = array("h")
    for freq, secs in tones:
        total = int(rate * secs)
        fade = max(1, int(rate * 0.015))
        for i in range(total):
            env = min(1.0, i / fade, (total - i) / fade)
            val = int(2800 * env * math.sin(2.0 * math.pi * freq * i / rate))
            samples.append(val)
    return encode_wav(samples.tobytes(), rate)


def play_chime(kind="wake"):
    with suppress(AssistantError, OSError, subprocess.SubprocessError):
        play_audio(render_chime(kind))


def speak_stream(chunks, *, cancel=None, length_scale=None, voice_name=None):
    """Stream text chunks into sentences, pipelining TTS synthesis and playback."""
    buffer = ""
    sentence_end = re.compile(r"^(.*?[.!?])(?:\s+|$)")

    def iter_sentences():
        nonlocal buffer
        for chunk in chunks:
            if cancel is not None and cancel.is_set():
                raise OperationCancelled
            if not chunk:
                continue
            buffer += chunk
            while True:
                match = sentence_end.match(buffer)
                if not match:
                    break
                sentence = match[1].strip()
                buffer = buffer[match.end():]
                if sentence:
                    yield sentence
        tail = buffer.strip()
        if tail:
            yield tail

    with ThreadPoolExecutor(max_workers=1) as pool:
        it = iter_sentences()
        first = next(it, None)
        if first is None:
            return
        future = pool.submit(render_speech, first, length_scale=length_scale, voice_name=voice_name)
        for nxt in it:
            if cancel is not None and cancel.is_set():
                raise OperationCancelled
            audio = future.result()
            future = pool.submit(render_speech, nxt, length_scale=length_scale, voice_name=voice_name)
            if audio:
                play_audio(audio, cancel=cancel)
        if cancel is not None and cancel.is_set():
            raise OperationCancelled
        audio = future.result()
        if audio:
            play_audio(audio, cancel=cancel)
