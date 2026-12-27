import array
import asyncio
import io
import wave

from openfall.core import voice
from openfall.core.config import Settings
from openfall.core.voice import SAMPLE_RATE, Recorder, native_voice, speakable, synthesize


def test_recorder_finishes_after_a_pause():
    recorder = Recorder(silence_seconds=1)
    quiet = array.array("h", [0] * 1600).tobytes()
    loud = array.array("h", [5000] * 1600).tobytes()
    recorder.add(quiet, now=0)
    assert not recorder.is_finished(now=50)  # Keeps waiting for the first words
    recorder.add(loud, now=51)
    assert not recorder.is_finished(now=51.5)
    assert recorder.is_finished(now=52.5)
    with wave.open(io.BytesIO(recorder.stop())) as file:
        assert file.getframerate() == SAMPLE_RATE
        assert file.getnframes() == 3200


def test_native_voice_follows_the_language(monkeypatch):
    async def voices():
        names = ("en-US-AriaNeural", "pt-PT-RaquelNeural", "pt-BR-ThalitaNeural")
        return [{"ShortName": name, "Locale": name[:5]} for name in names]

    monkeypatch.setattr(voice.edge_tts, "list_voices", voices)
    monkeypatch.setattr(voice, "_native", {})
    assert asyncio.run(native_voice("pt-BR")) == "pt-BR-ThalitaNeural"
    assert asyncio.run(native_voice("ko-KR")) == voice.BACKUP


def test_another_voice_steps_in(monkeypatch):
    class Communicate:
        def __init__(self, text, name):
            self.name = name

        async def stream(self):
            if self.name == Settings().voice:
                raise ConnectionError("closed")
            yield {"type": "audio", "data": self.name.encode()}

    monkeypatch.setattr(voice.edge_tts, "Communicate", Communicate)
    monkeypatch.setattr(voice, "_native", {"es-ES": "es-ES-ElviraNeural"})
    spoken = asyncio.run(synthesize("Hola", Settings(language="es-ES")))
    assert spoken == b"es-ES-ElviraNeural"


def test_formatting_is_not_read_aloud():
    text = "# Done\n- **Saved** [file](https://example.com)"
    assert speakable(text) == "Done\nSaved file"
    assert speakable(r"Saved to C:\Users\Anu\report.pdf ✅") == "Saved to report.pdf"


def test_speaks_several_languages():
    """Uses the online voice service, so this test needs internet access."""
    for text in ("Hello, I am ready.", "നമസ്കാരം, Notepad തുറന്നു.", "Listo."):
        assert len(asyncio.run(synthesize(text, Settings()))) > 1000


def hear(monkeypatch, heard, language="ml-IN"):
    monkeypatch.setattr(voice, "_recognise", lambda _, name: heard.get(name, []))
    return asyncio.run(voice.transcribe(b"", Settings(language=language)))


def test_fuller_transcript_is_shown_and_the_model_sees_all(monkeypatch):
    assert hear(monkeypatch, {}) == ("", "")
    both = {"ml-IN": ["എന്റെ കമ്പ്യൂട്ടറിൽ എത്ര സ്ഥലം"], "en-US": ["Hindi computer"]}
    text, note = hear(monkeypatch, both)
    assert text == both["ml-IN"][0]
    assert "Hindi computer" in note
    text, note = hear(monkeypatch, both, "en-US")
    assert text == "Hindi computer" and both["ml-IN"][0] not in note


def test_a_recording_becomes_flac():
    recorder = Recorder()
    recorder.add(b"\x10\x20" * SAMPLE_RATE)
    assert voice._audio(recorder.stop()).get_flac_data(convert_width=2)[:4] == b"fLaC"
