"""Every text that a person sees has to be in every language file, with the same parts."""

import ast
import json
import re
from html.parser import HTMLParser
from pathlib import Path
from xml.etree import ElementTree

import pytest

from openfall.brain.engines import PROVIDERS
from openfall.core import words
from openfall.core.config import Settings
from openfall.core.permissions import Risk
from openfall.core.registry import ToolRegistry
from openfall.core.voice import VOICES
from openfall.handset import Handset
from openfall.server import WEB_FILES
from tests.test_server import request, server  # noqa: F401

CODE = Path(words.__file__).parent.parent
WEB = CODE / "web"
ANDROID = CODE.parent / "mobile/app/src/main"
JAVA = ANDROID / "java/com/openfall/app"
FILES = sorted(WEB.glob("words-*.json"))
PLACE = re.compile(r"\{(\w+)\}")
# Names of products, and what only a broken program would show
SAME = {
    "OpenFall", "Ollama", "Esc", "Claude Code", "Anthropic API", "OpenAI API",
    "Google Gemini API", "OpenRouter", "Not found", "Not authorised", "Unknown provider",
    "No task is running", "API_KEY=abc123", "npx -y @modelcontextprotocol/server-memory",
}
TABLES = (
    "ACTIONS", "OUTCOMES", "EXAMPLES", "PHONE_SETTINGS", "APP_STEPS", "REPEATS", "PROBLEMS",
)
CONSTANTS = ("FREE_NOTE", "REMOVED")


# What the pages show


class Texts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.found = set()

    def handle_starttag(self, tag, attrs):
        self.found |= {
            value for name, value in attrs
            if name in ("title", "placeholder", "aria-label") and value
        }

    def handle_data(self, data):
        self.found.add(" ".join(data.split()))


def quoted(code):
    """The texts in single quotes, without those that are only for the program."""
    found = re.findall(r"'((?:[^'\\\n]|\\.)*)'", code)
    return {text.replace("\\'", "'") for text in found}


def page_texts():
    found = set()
    for path in WEB.glob("*.html"):
        parser = Texts()
        parser.feed(path.read_text(encoding="utf-8"))
        found |= {text for text in parser.found if re.search("[A-Za-z]", text)}
    for path in WEB.glob("*.js"):
        code = path.read_text(encoding="utf-8")
        found |= {
            text.replace("\\'", "'")
            for text in re.findall(r"\bt\(\s*'((?:[^'\\\n]|\\.)*)'", code)
        }
        found |= {text for text in re.findall(r"\?\? '([A-Z][^'\n]+\.)'\)", code)}
        found |= set(re.findall(r"label: '([^']+)'", code))
        for name in TABLES:
            whole = rf"^const {name} = [\[{{](.*?)^[\]}}];"
            if match := re.search(whole, code, re.M | re.S):
                texts = quoted(match[1])
                found |= {text for text in texts if re.match(r"[A-Z“]+[a-z]", text)}
            if match := re.search(rf"^const {name} = {{(.*)}};", code, re.M):
                found |= quoted(match[1])
        for name in CONSTANTS:
            if match := re.search(rf"^const {name} = (.*?);\n", code, re.M | re.S):
                found.add("".join(re.findall(r"'([^']*)'", match[1])))
    return found


# What Python sends to them


def as_text(node):
    """A string of the code. What is filled in becomes {1}, {2} and so on."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.IfExp):
        return as_text(node.body) + as_text(node.orelse)
    if isinstance(node, ast.JoinedStr):
        number, text = 0, ""
        for part in node.values:
            if isinstance(part, ast.Constant):
                text += part.value
            else:
                number += 1
                text += f"{{{number}}}"
        return [text]
    return []


def python_texts():
    """Those that must be translated, and all others."""
    shown, every = set(), set()
    for path in CODE.rglob("*.py"):
        if path.name == "prompt.py":
            continue  # Only the AI reads it
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            every.update(as_text(node))
            if isinstance(node, ast.Call):
                name = ast.unparse(node.func).rsplit(".", 1)[-1]
                if name in ("AgentError", "HTTPException", "_say", "translate"):
                    shown.update(text for item in node.args for text in as_text(item))
            if isinstance(node, ast.FunctionDef) and node.name == "undo_file_change":
                for item in ast.walk(node):
                    if isinstance(item, ast.Call) and "ToolError" in ast.unparse(item.func):
                        shown.update(as_text(item.args[0]))
            if isinstance(node, ast.Dict) and path.name in ("server.py", "handset.py"):
                for key, value in zip(node.keys, node.values, strict=True):
                    if key and ast.unparse(key) in ("'text'", "'description'"):
                        shown.update(as_text(value))
            if isinstance(node, ast.Assign) and path.name == "tailscale.py":
                if ast.unparse(node.targets[0]) in ("PREPARING", "STEPS"):
                    shown.update(text for item in ast.walk(node.value)
                                 for text in as_text(item) if " " in text)
            if isinstance(node, ast.FunctionDef) and node.name == "paused":
                shown.update(text for item in ast.walk(node) for text in as_text(item)
                             if text.startswith("I paused after {1}"))
            if isinstance(node, ast.Assign) and path.parent.name != "tools":
                target, value = ast.unparse(node.targets[0]), node.value
                if isinstance(value, ast.Tuple):  # text, quote = "…", …
                    target, value = "text", value.elts[0]
                if target in ("problem", "text", "FAILED", "WAYLAND", "STOPPED"):
                    shown.update(
                        text for text in as_text(value)
                        if re.search(r"[A-Za-z]{2} .*[.…}]$", text)
                    )
    registry = ToolRegistry()
    registry.load_package("openfall.tools")
    for tool in (*registry.all(), *Handset().registry.all()):
        if tool.risk != Risk.SAFE:
            shown.add(tool.description.split("\n\n")[0])
    shown.update(VOICES.values())
    shown.update(provider.label for provider in PROVIDERS.values())
    return {text for text in shown if re.search("[A-Za-z]{2}", text)} - SAME, every


def java_texts():
    found = set()
    for path in JAVA.glob("*.java"):
        code = path.read_text(encoding="utf-8")
        code = re.sub(r'"\s*\+\s*"', "", code)  # Long texts are written in parts
        code = re.sub(r'"\s*\+\s*[a-z]\w*\s*\+\s*"', "{1}", code)
        found.update(re.findall(r'"((?:[^"\\]|\\.)*)"', code))
    return found


def needed():
    return (page_texts() - SAME) | python_texts()[0]


# The files


def test_there_is_a_file_for_each_language_that_can_be_chosen():
    code = (WEB / "common.js").read_text(encoding="utf-8")
    table = re.search(r"const INTERFACES = {(.*)};", code)[1]
    offered = dict(re.findall(r"(\w+): '([^']+)'", table))
    assert offered.pop("en") == "English"
    names = {
        path.stem.removeprefix("words-"): json.loads(path.read_bytes())["English"]
        for path in FILES
    }
    assert names == offered and len(names) >= 3
    assert {path.name for path in FILES} <= WEB_FILES.keys()


@pytest.mark.parametrize("path", FILES, ids=lambda path: path.stem)
def test_nothing_is_missing_or_left_over(path):
    translated = json.loads(path.read_text(encoding="utf-8"))
    must = needed()
    assert sorted(must - translated.keys()) == []
    known = must | python_texts()[1] | java_texts() | {"English"}
    assert sorted(translated.keys() - known) == []


@pytest.mark.parametrize("path", FILES, ids=lambda path: path.stem)
def test_translations_keep_the_parts_that_change(path):
    for text, translated in json.loads(path.read_text(encoding="utf-8")).items():
        assert translated.strip(), text
        assert sorted(PLACE.findall(text)) == sorted(PLACE.findall(translated)), text
        assert "  " not in translated and translated == translated.strip(), text


def test_the_android_app_has_the_same_texts_in_every_language():
    texts = {
        path.parent.name: {
            item.get("name"): item.text for item in ElementTree.parse(path).getroot()
        }
        for path in (ANDROID / "res").glob("values*/strings.xml")
    }
    languages = [path.stem.replace("words", "values") for path in FILES]
    assert texts.keys() == {"values", *languages}
    for language in languages:
        assert texts[language].keys() == texts["values"].keys()
        for name, text in texts[language].items():
            assert text.count("%s") == texts["values"][name].count("%s"), (language, name)


def test_words_outside_the_pages():
    settings = Settings(interface="ar")
    assert words.translate("Quit", settings) != "Quit"
    assert words.translate("Quit", Settings(interface="en")) == "Quit"
    assert words.translate("Nobody translated this", settings) == "Nobody translated this"
    assert words.translate("Quit", Settings(interface="../../secret")) == "Quit"


def test_the_languages_are_served_without_secrets(server):  # noqa: F811
    status, data = request(server, "GET", "/web/words-ar.json", headers={
        "X-OpenFall-Token": ""})
    assert status == 200 and json.loads(data)["English"] == "العربية"
    assert request(server, "GET", "/web/words-xx.json")[0] == 404
