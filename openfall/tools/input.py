"""Keyboard and mouse input."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import Field

from openfall.core.permissions import Risk
from openfall.core.registry import tool
from openfall.desktop import desktop
from openfall.desktop.base import split_keys

# In the languages of the most common interfaces. The model is also told to use the
# true label, so a missing language only means that a card is not shown for a click.
RISKY_WORDS = (
    "delete", "remove", "erase", "format", "uninstall", "reset", "send", "submit",
    "post", "publish", "buy", "pay", "order", "purchase", "checkout", "transfer",
    "confirm", "allow", "install", "sign out", "log out", "shut down", "restart",
    "empty trash", "discard",
    "eliminar", "borrar", "enviar", "comprar", "pagar", "confirmar", "excluir",
    "supprimer", "envoyer", "acheter", "payer", "confirmer",
    "löschen", "senden", "kaufen", "bezahlen", "bestätigen",
    "удалить", "отправить", "купить", "оплатить", "删除", "发送", "购买", "支付",
    "削除", "送信", "購入", "支払", "삭제", "보내기", "구매", "결제",
    "حذف", "إرسال", "شراء", "دفع", "हटाएं", "भेजें", "खरीदें", "भुगतान",
    "ഇല്ലാതാക്ക", "നീക്കം", "അയയ്ക്ക", "വാങ്ങ", "പണമടയ്ക്ക", "സ്ഥിരീകരി",
)


def label_risk(label: str) -> Risk:
    """Buttons that send, buy or delete need approval."""
    text = label.casefold()
    return Risk.SENSITIVE if any(w in text for w in RISKY_WORDS) else Risk.CHANGE


def _typing_risk(arguments: dict[str, Any]) -> Risk:
    window = desktop.window(arguments["window"])
    return Risk.SENSITIVE if desktop.runs_commands(window) else Risk.CHANGE


def _keys_risk(arguments: dict[str, Any]) -> Risk:
    if "delete" in split_keys(arguments["keys"]):
        return Risk.SENSITIVE
    number = arguments["window"]
    window = desktop.window(number) if number else desktop.front()
    if window and desktop.runs_commands(window):
        return Risk.SENSITIVE
    return Risk.CHANGE


@tool(risk=_typing_risk)
def type_text(window: int, text: str) -> str:
    """Type text in any language into a window, at its current text cursor."""
    desktop.other_window(window)
    desktop.wait_for_user()
    desktop.focus(window)
    desktop.type_text(text)
    return f"Typed {len(text)} characters"


@tool(risk=_keys_risk)
def press_keys(
    keys: Annotated[str, Field(description="For example ctrl+s, alt+tab or enter")],
    window: Annotated[
        int, Field(description="Window to receive the keys, or 0 for a global shortcut")
    ] = 0,
) -> str:
    """Press a key or a keyboard shortcut."""
    if window:
        desktop.other_window(window)
        desktop.wait_for_user()
        desktop.focus(window)
    elif not desktop.is_system_shortcut(split_keys(keys)):
        front = desktop.front()
        if front:
            desktop.require_other(front)
    desktop.press(keys)
    return f"Pressed {keys}"


@tool(risk=lambda arguments: label_risk(arguments["target"]))
def click_screen(
    x: int,
    y: int,
    target: Annotated[str, Field(description="The visible label of what is clicked")],
    button: Literal["left", "right", "middle"] = "left",
    clicks: Annotated[int, Field(ge=1, le=3)] = 1,
) -> str:
    """Click a screen position. Prefer click_element when the control is listed."""
    desktop.wait_for_user()
    desktop.require_other_at(x, y)
    desktop.click(x, y, button, clicks)
    return f"Clicked {target} at {x}, {y}"


@tool(risk=Risk.CHANGE)
def drag_mouse(from_x: int, from_y: int, to_x: int, to_y: int) -> str:
    """Drag with the left mouse button from one screen position to another."""
    desktop.wait_for_user()
    desktop.require_other_at(from_x, from_y)
    desktop.drag((from_x, from_y), (to_x, to_y))
    return "Dragged"


@tool()
def scroll(
    x: int,
    y: int,
    notches: Annotated[int, Field(ge=-50, le=50, description="Positive scrolls up")],
) -> str:
    """Scroll the mouse wheel over a screen position."""
    desktop.wait_for_user()
    desktop.scroll(x, y, notches)
    return "Scrolled"
