"""Waits for "Hey OpenFall". Vosk recognises it here, so the sound goes nowhere.

Its speech model is downloaded once, when the user turns this on. The Android app has the
same in WakeWord.java and Ear.java.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import queue
import shutil
import threading
import time
import zipfile
from array import array
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from .config import WINDOWS, data_dir
from .voice import SAMPLE_RATE, open_microphone

log = logging.getLogger(__name__)

NAME = "vosk-model-small-en-us-0.15"
MODEL = f"https://alphacephei.com/vosk/models/{NAME}.zip"
MODEL_SIZE = 41_205_931
MODEL_SHA256 = "30f26242c4eb449f948e42cb302dd7a686cb29a3423a8367f99ff41780942498"
PHRASE = "hey open fall"
# With similar phrases to choose from, it does not mistake them for the real one.
GRAMMAR = [
    PHRASE, "hey", "open", "fall", "open the", "hey open the", "hey open all", "all",
    "file", "[unk]",
]
SURE = 0.95
MORE_BYTES = SAMPLE_RATE * 2 // 5  # A fifth of a second after the first guess
LOOK_BYTES = SAMPLE_RATE * 2 * 2 + MORE_BYTES
RETRY_SECONDS = 10
SILENT_SECONDS = 5  # Without any sound data, such as after the computer slept
FAILED = (
    "The speech model for “Hey OpenFall” could not be prepared. Check the internet "
    "connection, then save the settings again."
)


def model_folder() -> Path:
    return data_dir() / NAME


def download_model(report: Callable[[int], None] = lambda percent: None) -> Path:
    """Fetch the speech model, and refuse a file that was changed."""
    folder = model_folder()
    if folder.is_dir():
        return folder
    part = folder.with_suffix(".part")
    archive = part / "model.zip"
    shutil.rmtree(part, ignore_errors=True)
    part.mkdir()
    try:
        digest, size, shown = hashlib.sha256(), 0, -1
        with httpx.stream("GET", MODEL, timeout=30) as response, archive.open("wb") as file:
            response.raise_for_status()
            for chunk in response.iter_bytes():
                size += len(chunk)
                if size > MODEL_SIZE:
                    break
                file.write(chunk)
                digest.update(chunk)
                percent = size * 100 // MODEL_SIZE
                if percent // 5 != shown:
                    shown = percent // 5
                    report(percent)
        if digest.hexdigest() != MODEL_SHA256:
            raise OSError("The checksum of the speech model is wrong, so it is not used")
        with zipfile.ZipFile(archive) as content:
            content.extractall(part)  # Never writes outside this folder
        (part / NAME).replace(folder)
    finally:
        shutil.rmtree(part, ignore_errors=True)
    return folder


def load_model(folder: Path) -> Any:
    import vosk

    vosk.SetLogLevel(-1)
    path = str(folder)
    if WINDOWS and not path.isascii():  # Vosk cannot open such a path there
        import win32api

        path = win32api.GetShortPathName(path)
    return vosk.Model(path)


class Ear:
    """Finds the phrase in sound that arrives in small parts.

    The first guess comes at once, but "They opened four" sounds nearly the same. So a
    second look at the last two seconds has to be sure of each word.
    """

    def __init__(self, model: Any) -> None:
        import vosk

        self._new = lambda: vosk.KaldiRecognizer(model, SAMPLE_RATE, json.dumps(GRAMMAR))
        self._recogniser = self._new()
        self._last = bytearray()
        self._left = 0  # Bytes until the second look

    def hears(self, sound: bytes) -> bool:
        """Whether the phrase was just said."""
        self._last += sound
        del self._last[:-LOOK_BYTES]
        if self._left > 0:
            self._left -= len(sound)
            if self._left > 0:
                return False
            self._recogniser = self._new()
            return self._is_sure()
        recogniser = self._recogniser
        finished = recogniser.AcceptWaveform(sound)
        if PHRASE in (recogniser.Result() if finished else recogniser.PartialResult()):
            self._left = MORE_BYTES
        return False

    def _is_sure(self) -> bool:
        recogniser = self._new()
        recogniser.SetWords(True)
        recogniser.AcceptWaveform(bytes(self._last))
        words = json.loads(recogniser.FinalResult()).get("result", [])
        sure = [word["word"] for word in words if word["conf"] >= SURE]
        return PHRASE in " ".join(sure)


def chime() -> bytes:
    """Two short tones, as 16-bit sound."""
    samples = array("h")
    for tone in (660, 990):
        count = SAMPLE_RATE // 11
        for n in range(count):
            loud = 5000 * math.sin(math.pi * n / count)  # Fades in and out
            samples.append(round(loud * math.sin(2 * math.pi * tone * n / SAMPLE_RATE)))
    return samples.tobytes()


class WakeWord:
    """Holds the microphone while it listens. Its methods may be called from any thread."""

    def __init__(
        self, heard: Callable[[], None], changed: Callable[[], None] = lambda: None
    ) -> None:
        self.note = ""  # For the settings, while it is not ready
        self._heard = heard
        self._changed = changed
        self._lock = threading.Lock()
        self._model: Any = None
        self._preparing: threading.Thread | None = None
        self._failed = False
        self._listening: threading.Thread | None = None
        self._stopped = threading.Event()

    def try_again(self) -> None:
        """After a failed download, only the user starts another one."""
        self._failed = False

    def start(self) -> None:
        with self._lock:
            if self._model is None:
                if self._preparing is None and not self._failed:
                    self._stopped.clear()
                    self._preparing = threading.Thread(target=self._prepare, daemon=True)
                    self._preparing.start()
                return
            if self._listening is not None and self._listening.is_alive():
                return
            self._stopped = stopped = threading.Event()
            self._listening = threading.Thread(
                target=self._listen, args=(self._model, stopped), daemon=True
            )
            self._listening.start()

    def stop(self) -> None:
        """Returns when the microphone is free."""
        with self._lock:
            self._stopped.set()
            if self._listening not in (None, threading.current_thread()):
                self._listening.join(3)
            self._listening = None

    def turn_off(self) -> None:
        """The speech model is not needed any more, so its memory becomes free."""
        self.stop()
        self._model = None
        self.note = ""

    def _say(self, note: str) -> None:
        self.note = note
        self._changed()

    def _prepare(self) -> None:
        model = None
        try:
            folder = download_model(lambda percent: self._say(
                f"Downloading the speech model once, 39 MB: {percent}%"
            ))
            model = load_model(folder)
            note = ""
        except Exception as exc:  # Also Vosk's own, such as for a damaged file
            log.warning("The wake word is not available: %s", exc)
            self._failed = True
            note = FAILED
        with self._lock:
            self._model = model
            self._preparing = None
        self._say(note)

    def _listen(self, model: Any, stopped: threading.Event) -> None:
        while not stopped.is_set():
            try:
                if self._wait_for_phrase(model, stopped):
                    self._heard()
                    return
            except Exception as exc:  # No microphone, or it was unplugged
                log.info("The wake word cannot listen now: %s", exc)
                stopped.wait(RETRY_SECONDS)

    def _wait_for_phrase(self, model: Any, stopped: threading.Event) -> bool:
        sounds: queue.Queue[bytes] = queue.Queue()
        stream = open_microphone(sounds.put)
        try:
            ear = Ear(model)
            last = time.monotonic()
            while not stopped.is_set() and time.monotonic() - last < SILENT_SECONDS:
                try:
                    sound = sounds.get(timeout=0.2)
                except queue.Empty:
                    continue
                last = time.monotonic()
                if ear.hears(sound):
                    return not stopped.is_set()
            return False  # Also when the microphone has to be opened again
        finally:
            stream.close()
