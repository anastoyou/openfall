"""Reading an answer aloud while it is still being written, in a browser without sound."""

import io
import re
import time
import wave

import pytest
from playwright.sync_api import Error, sync_playwright

from openfall import server as server_module
from openfall.server import WEB
from tests.test_claude_code import log, server  # noqa: F401
from tests.test_phone import phone  # noqa: F401

# What both pages have around common.js. A sound is its own text, and lasts until next().
PAGE = """
const $ = id => document.getElementById(id);
let busy = false;
const asked = [], played = [], notices = [];
let failing = false;
let newest = '';
URL.createObjectURL = sound => { newest = sound.words; return 'blob:sound'; };
class Audio {
  src = ''; paused = true; ended = false;
  async play() {
    this.paused = false; this.ended = false;
    played.push(newest);
  }
  pause() {
    if (this.paused) return;
    this.paused = true;
    setTimeout(() => this.onpause?.());  // Late, as in a browser
  }
  removeAttribute() { this.src = ''; }
}
const loadSpeech = async text => {
  asked.push(text);
  if (failing) throw new Error('The voice service is not available');
  return {words: text, size: text.length};
};
const notice = text => notices.push(text);
const updateStatus = () => {};
// Nothing here takes time, so all that can happen has happened when a timer comes
const settle = () => new Promise(resolve => setTimeout(resolve, 5));
async function next() {
  player.paused = true; player.ended = true;
  player.onpause?.(); player.onended?.();
  await settle();
}
// Like an AI, in small pieces. What is there already was written before.
async function write(text, size = 7, there = 0) {
  for (let end = there + size; end < text.length + size; end += size)
    readAnswer({type: 'partial', text: text.slice(0, end)});
  await settle();
}
async function hearAll() {
  for (let i = 0; i < 50 && speech; i++) await next();
}
"""


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as play:
        for channel in ("msedge", "chrome", None):
            try:
                found = play.chromium.launch(channel=channel)
            except Error:
                continue
            yield found
            found.close()
            return
        pytest.skip("No browser")


@pytest.fixture
def page(browser):
    page = browser.new_page()
    page.add_script_tag(content=PAGE)
    page.add_script_tag(content=(WEB / "common.js").read_text(encoding="utf-8"))
    yield page
    assert page.evaluate("notices.length < 2")
    page.close()


ANSWER = (
    "I found **three files**. The newest one is `report.pdf`, from today!\n\n"
    "1. First, e.g. this one.\n2. Dr. Smith wrote the second. It costs 3.50 dollars.\n"
    "```python\nprint('Never read this. Really.')\n```\n"
    "\u0647\u0644 \u062a\u0631\u064a\u062f \u0641\u062a\u062d\u0647\u061f "
    "\u0646\u0639\u0645. \u0928\u092e\u0938\u094d\u0924\u0947\u0964 "
    "\u0920\u0940\u0915 \u0939\u0948\u0964 The end"
)


def words(text):
    return re.sub(r"```.*?```", " ", text, flags=re.S).split()


def test_starts_with_the_first_sentence_while_the_rest_is_written(page):
    page.evaluate("write('Hello there. I am loo')")
    assert page.evaluate("played") == ["Hello there."]
    assert page.evaluate("asked") == ["Hello there."]  # The second one is not complete
    page.evaluate("write('Hello there. I am looking for it now. Just a mom', 7, 21)")
    assert page.evaluate("asked") == ["Hello there.", "I am looking for it now."]
    assert page.evaluate("played.length") == 1  # Still the first
    assert page.evaluate("next().then(() => played)")[1] == "I am looking for it now."


def test_the_next_parts_are_loaded_in_time(page):
    text = " ".join(f"Sentence {number} is here." for number in range(20))
    page.evaluate("text => speak(text) && settle()", text)
    asked = page.evaluate("asked")
    assert asked[:2] == ["Sentence 0 is here.", "Sentence 1 is here."]
    # One is played and three are ready. The later ones are longer, but not too long.
    assert len(asked) == 4 and 60 < len(asked[3]) <= 120
    page.evaluate("next()")
    assert page.evaluate("[played.length, asked.length]") == [2, 5]
    page.evaluate("hearAll()")
    assert " ".join(page.evaluate("played")) == text


def test_a_number_ends_a_sentence_but_not_in_a_list(page):
    page.evaluate("write('I found 12. 1. First. Then')")
    page.evaluate("hearAll()")
    assert page.evaluate("played") == ["I found 12.", "1. First."]


@pytest.mark.parametrize("size", [1, 5, 40, 1000])
def test_everything_is_read_once_and_in_order(page, size):
    done = page.evaluate(
        """async ([text, size]) => {
            await write(text, size);
            readAnswer({type: 'reply', text});
            const done = endSpeech();
            await hearAll();
            return done;
        }""", [ANSWER, size])
    played = page.evaluate("played")
    assert done is True and words(" ".join(played)) == words(ANSWER)
    assert played[0] == "I found **three files**."
    assert not any(part.endswith((" 2.", "Dr.", "e.g.")) for part in played)
    assert page.evaluate("speech") is None


def test_notes_between_the_steps_and_answers_in_one_piece(page):
    page.evaluate("""async () => {
        await write('\\nI look at the folder. Then');
        readAnswer({type: 'progress', text: 'I look at the folder. Then I open it'});
        readAnswer({type: 'tool_start', text: 'nothing'});
        await write('Done. It is open');  // The next part begins anew
        readAnswer({type: 'reply', text: 'Done. It is open.'});
        endSpeech();
        await hearAll();
    }""")
    assert " ".join(page.evaluate("played")) == (
        "I look at the folder. Then I open it Done. It is open.")
    # Other AI services do not send parts, and the final text can be another one
    page.evaluate("""async () => {
        played.length = 0;
        expectAnswer();
        await write('Something else. And');
        readAnswer({type: 'reply', text: 'All of it. In one piece.'});
        endSpeech();
        await hearAll();
    }""")
    assert " ".join(page.evaluate("played")) == (
        "Something else. All of it. In one piece.")


def test_stop_is_at_once_and_lasts_until_the_next_message(page):
    result = page.evaluate("""async () => {
        await write('One is here. Two is here. Three');
        const done = endSpeech();
        silence();
        await write('One is here. Two is here. Three is here. Four');
        readAnswer({type: 'reply', text: 'One is here. Two is here. Three is here. Four.'});
        return [await done, await endSpeech(), player.paused, speech, played.length];
    }""")
    assert result == [False, True, True, None, 1]
    page.evaluate("""async () => {
        played.length = 0;
        expectAnswer();
        await write('A new answer. It');
    }""")
    assert page.evaluate("played") == ["A new answer."]


def test_the_late_end_of_a_stopped_sound_skips_nothing(page):
    page.evaluate("""async () => {
        await write('One is here. Two');
        stopSpeaking();  // Its pause event comes later
        expectAnswer();
        await write('New one. New two. New three. New');
    }""")
    assert page.evaluate("played") == ["One is here.", "New one."]


def test_the_answer_to_a_waiting_message_follows(page):
    page.evaluate("""async () => {
        await write('First answer. Its end.\\n');
        const first = endSpeech();
        expectAnswer();
        await write('Second answer. Its');
        readAnswer({type: 'reply', text: 'Second answer. Its end.'});
        endSpeech();
        await hearAll();
        await first;
    }""")
    assert " ".join(page.evaluate("played")) == (
        "First answer. Its end. Second answer. Its end.")


def test_a_problem_is_told_once(page):
    page.evaluate("""async () => {
        failing = true;
        await write('One is here. Two is here. Three is here. Four');
        await write('One is here. Two is here. Three is here. Four is here. Five');
    }""")
    assert page.evaluate("notices") == ["The voice service is not available"]
    assert page.evaluate("speech") is None


def silent_sound(seconds):
    file = io.BytesIO()
    with wave.open(file, "wb") as sound:
        sound.setnchannels(1)
        sound.setsampwidth(2)
        sound.setframerate(8000)
        sound.writeframes(bytes(int(16000 * seconds)))
    return file.getvalue()


def test_the_real_page_reads_while_claude_code_writes(  # noqa: F811
    server, browser, monkeypatch  # noqa: F811
):
    parts = []

    async def synthesize(text, _):
        parts.append(text)
        return silent_sound(0.3)

    def until(condition):
        end = time.monotonic() + 20
        while not page.evaluate(condition):
            assert time.monotonic() < end, (condition, parts)
            page.wait_for_timeout(30)

    def say(text):
        parts.clear()
        page.fill("#input", text)
        page.click("#send")

    monkeypatch.setattr(server_module, "synthesize", synthesize)
    server.service.settings.speak_replies = True
    page = browser.new_page()
    page.goto(server.new_url())
    page.wait_for_selector(".welcome")
    say("Tell me slowly")
    until("!player.paused")
    assert page.evaluate("busy") and parts[0] == "This is sentence number 1."
    until("!busy && !speech")
    assert " ".join(parts) == " ".join(
        f"This is sentence number {number}." for number in range(1, 6))
    say("And slowly again")
    until("!player.paused")
    say("Hello")  # Waits for its turn, but the reading ends
    until("player.paused && !speech")
    page.wait_for_selector("text=Hello!")
    until("!busy && !speech")
    # Parts of the first answer may have been on their way, but not all
    assert parts[-2:-1] == ["Hello!"] and "This is sentence number 5." not in parts, parts
    say("Once more, slowly")
    until("!player.paused")
    page.click("#stop")
    assert page.evaluate("player.paused && !speech")
    until("!busy")
    assert page.evaluate("!speech") and "This is sentence number 5." not in parts
    page.close()


def test_the_phones_two_windows_share_the_choice(server, phone, browser):  # noqa: F811
    context = browser.new_context()
    first, second = context.new_page(), context.new_page()
    first.goto(f"http://127.0.0.1:{phone.port}/#{phone.service.remote._code}")
    first.wait_for_selector(".welcome")
    second.goto(f"http://127.0.0.1:{phone.port}/")
    second.wait_for_selector(".welcome")
    for on in ("true", "false"):
        first.evaluate("$('speak-replies').click()")
        second.wait_for_selector(f"#speak-replies[aria-checked={on}]", state="attached")
        assert second.evaluate("String(speakReplies)") == on
    first.evaluate("localStorage.setItem('interface', 'ar')")
    second.wait_for_selector("html[lang=ar]")
    context.close()
