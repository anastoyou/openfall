"""Microphone recording, speech recognition and spoken replies. No key is needed."""

from __future__ import annotations

import array
import asyncio
import ctypes.util
import io
import json
import logging
import re
import subprocess
import tempfile
import threading
import time
import wave
from collections.abc import Callable
from pathlib import Path
from typing import Any

import edge_tts

from .config import LINUX, MACOS, Settings, resource, spoken_languages
from .errors import AgentError

log = logging.getLogger(__name__)

SAMPLE_RATE = 16_000
SPEECH_LEVEL = 500  # Loudness of 16-bit audio that counts as speech
MAX_SECONDS = 120
# These voices speak many languages, also mixed in one sentence.
VOICES = {
    "en-US-AvaMultilingualNeural": "Ava (woman)",
    "en-US-EmmaMultilingualNeural": "Emma (woman)",
    "en-US-AndrewMultilingualNeural": "Andrew (man)",
    "en-US-BrianMultilingualNeural": "Brian (man)",
    "native": "A native voice of my language",
}
BACKUP = "en-US-AriaNeural"
EMOJI = re.compile("[\u2190-\u2bff\ufe0f\U0001f000-\U0001faff]+")
WINDOWS_PATH = re.compile(r"\b[A-Za-z]:\\(?:[^\\\s`\"']+\\)*([^\\\s`\"']+)")
VOICE_NOTE = (
    "[This message was spoken. The same recording was transcribed for each language "
    "below, best guess first. Guesses in the wrong language are nonsense, and app or "
    "setting names are often misheard. Act on what was most likely said, and reply in "
    "the language that was really spoken. Your answer will be heard, not read, so use one "
    "or two short sentences and no lists, unless more was asked for.] "
)


def loudness(data: bytes) -> float:
    samples = array.array("h", data[: len(data) // 2 * 2])
    if not samples:
        return 0.0
    return (sum(value * value for value in samples) / len(samples)) ** 0.5


def _load_sounddevice() -> Any:
    included = resource("bin", "libportaudio.so.2")
    if LINUX and included.exists():
        # The packaged app brings the library that sounddevice looks for in the system.
        usual = ctypes.util.find_library
        ctypes.util.find_library = lambda name: str(included)
        try:
            import sounddevice
        finally:
            ctypes.util.find_library = usual
    else:
        import sounddevice
    return sounddevice


def open_microphone(hear: Callable[[bytes], None]) -> Any:
    """Start listening, or say why that does not work. The result has to be closed."""
    try:
        sounddevice = _load_sounddevice()
    except OSError as exc:  # Its library is missing, which only happens on Linux
        raise AgentError(
            "The microphone needs the PortAudio library. Install the package "
            "libportaudio2 (portaudio on Fedora and Arch), then start OpenFall again."
        ) from exc
    try:
        stream = sounddevice.RawInputStream(
            samplerate=SAMPLE_RATE,
            channels=1,
            dtype="int16",
            blocksize=SAMPLE_RATE // 20,
            callback=lambda data, *_: hear(bytes(data)),
        )
        stream.start()
    except sounddevice.PortAudioError as exc:
        raise AgentError(
            "The microphone could not be used. Check that it is connected."
            if LINUX
            else "The microphone could not be used. Check that it is connected and allowed "
            "in the system's privacy settings."
        ) from exc
    return stream


def play(sound: bytes) -> None:
    """Play 16-bit sound and wait for its end. Without a speaker, nothing happens."""
    try:
        sounddevice = _load_sounddevice()
        with sounddevice.RawOutputStream(
            samplerate=SAMPLE_RATE, channels=1, dtype="int16"
        ) as stream:
            stream.write(sound)
    except Exception as exc:
        log.info("A sound could not be played: %s", exc)


class Recorder:
    """Records until stop() is called. `finished` turns true after the user pauses."""

    def __init__(
        self, silence_seconds: float = 0.8, wait_seconds: float = MAX_SECONDS
    ) -> None:
        self.silence_seconds = silence_seconds
        self.wait_seconds = wait_seconds  # For the first word
        self._chunks: list[bytes] = []
        self._lock = threading.Lock()
        self._stream: Any = None
        self._started = 0.0
        self._last_speech: float | None = None

    def add(self, data: bytes, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        loud = loudness(data) > SPEECH_LEVEL
        with self._lock:
            self._chunks.append(data)
            if loud:
                self._last_speech = now

    def is_finished(self, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        if self._stream is not None and now - self._started > MAX_SECONDS:
            return True
        with self._lock:
            last = self._last_speech
        if last is None:
            return self._stream is not None and now - self._started > self.wait_seconds
        return now - last > self.silence_seconds

    @property
    def finished(self) -> bool:
        return self.is_finished()

    @property
    def heard_speech(self) -> bool:
        return self._last_speech is not None

    def start(self) -> None:
        self._started = time.monotonic()
        self._stream = open_microphone(self.add)

    def stop(self) -> bytes:
        """Stop recording and return a WAV file."""
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None
        with self._lock:
            audio = b"".join(self._chunks)
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as file:
            file.setnchannels(1)
            file.setsampwidth(2)
            file.setframerate(SAMPLE_RATE)
            file.writeframes(audio)
        return buffer.getvalue()


def _convert_on_mac(wav: bytes) -> bytes:
    """Make a FLAC file with macOS's own converter.

    The one inside SpeechRecognition is for Intel, so new Macs may not run it.
    """
    with tempfile.TemporaryDirectory() as folder:
        source, target = Path(folder) / "speech.wav", Path(folder) / "speech.flac"
        source.write_bytes(wav)
        subprocess.run(
            ["/usr/bin/afconvert", "-f", "flac", "-d", "flac", source, target],
            check=True, capture_output=True, timeout=30,
        )
        return target.read_bytes()


def _audio(wav: bytes) -> Any:
    import speech_recognition

    with wave.open(io.BytesIO(wav)) as file:
        audio = speech_recognition.AudioData(
            file.readframes(file.getnframes()), file.getframerate(), file.getsampwidth()
        )
    if MACOS:
        audio.get_flac_data = lambda **_: _convert_on_mac(wav)
    return audio


def _recognise(wav: bytes, language: str) -> list[str]:
    """What Google's free speech service heard, best guess first. Needs no key."""
    import speech_recognition

    recogniser = speech_recognition.Recognizer()
    recogniser.operation_timeout = 20
    try:
        result = recogniser.recognize_google(
            _audio(wav), language=language, show_all=True
        )
    except speech_recognition.UnknownValueError:
        return []
    except (speech_recognition.RequestError, TimeoutError) as exc:
        raise AgentError(
            "The free speech service did not answer. Check the internet connection, "
            "or type your message."
        ) from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise AgentError(
            "The recording could not be converted. Install the program flac, or type "
            "your message."
        ) from exc
    guesses = result.get("alternative", []) if isinstance(result, dict) else []
    return [item["transcript"] for item in guesses if item.get("transcript")]


async def transcribe(wav: bytes, settings: Settings) -> tuple[str, str]:
    """Turn speech into text, plus a note with the other guesses for the AI model.

    The model settles which language was spoken while it works on the request, because
    asking it separately first would make the user wait. No words give empty strings.
    """
    languages = spoken_languages(settings)
    results = await asyncio.gather(
        *(asyncio.to_thread(_recognise, wav, language) for language in languages)
    )
    heard = {
        name: guesses for name, guesses in zip(languages, results, strict=True) if guesses
    }
    if not heard:
        return "", ""
    # Speech in the other language loses most of its words.
    text = max((guesses[0] for guesses in heard.values()), key=lambda t: len(t.split()))
    return text, spoken_note(heard)


def spoken_note(heard: dict[str, list[str]]) -> str:
    """What the AI is told about a message that was spoken."""
    return VOICE_NOTE + json.dumps(heard, ensure_ascii=False)


_native: dict[str, str] = {}


async def native_voice(language: str) -> str:
    """The first voice made for a language, or the English backup."""
    if language not in _native:
        try:
            found = await edge_tts.list_voices()
        except Exception as exc:
            log.warning("The list of voices is not available: %s", exc)
            return BACKUP
        short = language.split("-")[0]
        names = [v["ShortName"] for v in found if v["Locale"] == language]
        names += [v["ShortName"] for v in found if v["Locale"].split("-")[0] == short]
        _native[language] = names[0] if names else BACKUP
    return _native[language]


def speakable(text: str) -> str:
    """Remove formatting that sounds wrong when read aloud."""
    text = re.sub(r"```.*?```", " ", text, flags=re.DOTALL)
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"https?://\S+", " ", text)
    text = WINDOWS_PATH.sub(r"\1", text)  # Only the name at the end of a path
    text = EMOJI.sub(" ", text)
    text = re.sub(r"^\s*(?:#+|[-*+])\s+", "", text, flags=re.MULTILINE)
    return re.sub(r"[*`|]+", "", text).strip()


async def synthesize(text: str, settings: Settings) -> bytes:
    """Return MP3 speech, or nothing if there is nothing to say."""
    text = speakable(text)
    if not text:
        return b""
    language = spoken_languages(settings)[0]
    # The online service sometimes refuses a voice once, so there are three tries.
    tries = [settings.voice, settings.voice, "native"]
    problem: Exception | None = None
    for name in tries:
        voice = await native_voice(language) if name == "native" else name
        audio = bytearray()
        try:
            async for chunk in edge_tts.Communicate(text, voice).stream():
                if chunk["type"] == "audio":
                    audio += chunk["data"]
            return bytes(audio)
        except Exception as exc:
            log.warning("The voice %s did not answer: %s", voice, exc)
            problem = exc
    raise AgentError(f"The voice service is not available: {problem}") from problem
