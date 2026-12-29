"""Test "Hey OpenFall" on the computer, without a microphone or the real speech model."""

import hashlib
import io
import json
import sys
import threading
import time
import zipfile
from contextlib import contextmanager
from types import SimpleNamespace

import httpx
import pytest

from openfall import server as server_module
from openfall.core import voice, wake
from openfall.core.voice import Recorder
from tests.test_server import events, request, server, wait_for  # noqa: F401

BLOCK = b"\1\0" * (voice.SAMPLE_RATE // 20)


def until(ready):
    deadline = time.monotonic() + 10
    while not ready():
        assert time.monotonic() < deadline, "This did not happen in time"
        time.sleep(0.01)


@pytest.fixture
def vosk(monkeypatch):
    """Hears what the test puts into `said`, one entry for each block of sound."""
    result = SimpleNamespace(said=[], sure=[1.0, 1.0, 1.0], SetLogLevel=lambda _: None)

    class Recogniser:
        def __init__(self, model, rate, grammar):
            assert rate == 16_000 and wake.PHRASE in json.loads(grammar)
            self.now = ""

        def SetWords(self, on):
            pass

        def AcceptWaveform(self, sound):
            if len(sound) == len(BLOCK) and result.said:
                self.now = result.said.pop(0)
            return False

        def PartialResult(self):
            return json.dumps({"partial": self.now})

        def FinalResult(self):
            pairs = zip(wake.PHRASE.split(), result.sure, strict=True)
            return json.dumps({"result": [{"word": w, "conf": c} for w, c in pairs]})

    result.KaldiRecognizer = Recogniser
    result.Model = lambda path: path
    monkeypatch.setitem(sys.modules, "vosk", result)
    return result


@pytest.mark.parametrize(("said", "sure", "heard"), [
    (["", "hey", "hey open", "hey open fall"], [1, 1, 1], True),
    (["", "hey", "hey open", "hey open fall"], [1, 1, 0.8], False),  # Nearly the same
    (["hey open the", "open fall"], [1, 1, 1], False),
])
def test_the_phrase_needs_a_sure_second_look(vosk, said, sure, heard):
    vosk.said, vosk.sure = said, sure
    ear = wake.Ear("model")
    answers = [ear.hears(BLOCK) for _ in range(20)]
    assert answers.count(True) == int(heard)
    if heard:  # Soon after the words, but not before the last one is complete
        assert 3 < answers.index(True) < 10


def archive():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as file:
        file.writestr(f"{wake.NAME}/conf/mfcc.conf", "x")
        file.writestr("../../outside.txt", "x")
    return buffer.getvalue()


@pytest.fixture
def site(monkeypatch):
    """The site of the speech model."""
    result = SimpleNamespace(data=archive(), asked=0)

    @contextmanager
    def stream(method, url, **_):
        result.asked += 1
        yield SimpleNamespace(
            raise_for_status=lambda: None,
            iter_bytes=lambda: iter([result.data[:100], result.data[100:]]),
        )

    monkeypatch.setattr(httpx, "stream", stream)
    monkeypatch.setattr(wake, "MODEL_SIZE", len(result.data))
    monkeypatch.setattr(wake, "MODEL_SHA256", hashlib.sha256(result.data).hexdigest())
    return result


def test_the_model_is_checked_and_downloaded_once(tmp_path, monkeypatch, site):
    monkeypatch.setenv("OPENFALL_DATA_DIR", str(tmp_path / "data"))
    good, site.data = site.data, site.data[:-1] + b"!"
    with pytest.raises(OSError, match="checksum"):
        wake.download_model()
    site.data = good + b"more"
    with pytest.raises(OSError, match="checksum"):
        wake.download_model()
    assert not list((tmp_path / "data").iterdir())
    site.data, shown = good, []
    for _ in range(2):
        assert (wake.download_model(shown.append) / "conf" / "mfcc.conf").exists()
    assert site.asked == 3 and shown[-1] == 100
    assert [path.name for path in tmp_path.rglob("*.txt")] == []
    assert [path.name for path in (tmp_path / "data").iterdir()] == [wake.NAME]


class Microphone:
    """Gives blocks of sound until it is closed, and counts how often it is open."""

    def __init__(self):
        self.open = self.opened = 0
        self.broken = False

    def __call__(self, hear):
        if self.broken:
            raise voice.AgentError("No microphone")
        self.open += 1
        self.opened += 1
        ended = threading.Event()

        def run():
            while not ended.wait(0.002):
                hear(BLOCK)

        threading.Thread(target=run, daemon=True).start()

        def close():
            assert not ended.is_set()
            ended.set()
            self.open -= 1

        return SimpleNamespace(close=close, stop=lambda: None)


@pytest.fixture
def microphone(monkeypatch):
    result = Microphone()
    monkeypatch.setattr(wake, "open_microphone", result)
    monkeypatch.setattr(voice, "open_microphone", result)
    monkeypatch.setattr(wake, "RETRY_SECONDS", 0.05)
    return result


def test_it_waits_for_the_microphone_and_frees_it(vosk, microphone, site):
    heard = []
    microphone.broken = True
    word = wake.WakeWord(lambda: heard.append(1), lambda: word.start())
    word.start()
    until(lambda: word._listening)
    time.sleep(0.1)
    microphone.broken = False
    until(lambda: microphone.open)
    word.start()  # Again, which changes nothing
    word.stop()
    assert microphone.open == 0 and not heard
    vosk.said = [wake.PHRASE]
    word.start()
    until(lambda: heard)
    until(lambda: microphone.open == 0)
    time.sleep(0.05)
    assert heard == [1]


def test_a_failed_download_waits_for_the_user(vosk, microphone, site):
    good, site.data = site.data, b"wrong"
    notes = []
    word = wake.WakeWord(lambda: None, lambda: notes.append(word.note))
    word.start()
    until(lambda: notes and "connection" in notes[-1])
    word.start()
    assert site.asked == 1
    site.data = good
    word.try_again()
    word.start()
    until(lambda: notes[-1] == "")
    word.turn_off()
    assert word._model is None


@pytest.fixture
def waiting(vosk, microphone, site, server, monkeypatch):  # noqa: F811
    monkeypatch.setattr(server_module, "play", lambda sound: None)
    settings = {**server.service.settings.model_dump(), "wake_word": True}
    assert request(server, "PUT", "/api/settings", settings)[0] == 200
    until(lambda: microphone.open)
    return server


def test_the_words_start_a_recording(waiting, vosk, microphone, monkeypatch):
    monkeypatch.setattr(server_module, "WAKE_WAIT_SECONDS", 0.5)
    with events(waiting) as socket:
        vosk.said = [wake.PHRASE]
        wait_for(socket, "wake")
        assert request(waiting, "POST", "/api/record", {"action": "start"})[0] == 200
        assert wait_for(socket, "recording")["state"] == "listening"
        assert microphone.open == 1  # Only the recording
        ended = wait_for(socket, "recording")  # Nobody spoke
        assert ended["state"] == "off" and ended["nothing_said"]
        opened = microphone.opened
        until(lambda: microphone.opened >= opened and microphone.open == 1)


def test_the_microphone_rests_during_a_task(waiting, microphone):
    with events(waiting) as socket:
        request(waiting, "POST", "/api/chat", {"text": "ask for permission"})
        question = wait_for(socket, "approval")
        until(lambda: microphone.open == 0)
        answer = {"id": question["id"], "approved": False}
        request(waiting, "POST", "/api/approval", answer)
        wait_for(socket, "idle")
        until(lambda: microphone.open)
    settings = {**waiting.service.settings.model_dump(), "wake_word": False}
    request(waiting, "PUT", "/api/settings", settings)
    until(lambda: microphone.open == 0)


def test_a_closed_browser_is_opened_first(waiting, vosk, monkeypatch):
    sockets = []
    monkeypatch.setattr(
        waiting.service.window, "show", lambda: sockets.append(events(waiting)),
        raising=False,
    )
    vosk.said = [wake.PHRASE]
    until(lambda: sockets)
    with sockets[0] as socket:
        assert wait_for(socket, "wake")


def test_a_recording_ends_when_nobody_speaks():
    recorder = Recorder(wait_seconds=8)
    recorder._stream, recorder._started = object(), 100.0
    assert not recorder.is_finished(now=107)
    assert recorder.is_finished(now=109)
    recorder.add(b"\x00\x20" * 800, now=109)
    assert not recorder.is_finished(now=109.5)
    assert recorder.is_finished(now=110)
