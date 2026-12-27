"""Which window is above which, without opening one."""

import sys
from types import SimpleNamespace

import pytest

from openfall.window.macos import MacWindow

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Only for Windows")


def test_a_pinned_mac_window_makes_room_for_a_task():
    view = MacWindow()
    view.pin(True)  # Before the window exists
    view.window = SimpleNamespace(on_top=None, restore=lambda: None)
    seen = []
    for change, on in (
        (view.pin, True), (view.working, True), (view.attention, True),
        (view.attention, False), (view.working, False), (view.pin, False),
    ):
        change(on)
        seen.append(view.window.on_top)
    assert seen == [True, False, True, False, True, False]


@pytest.fixture
def view(monkeypatch):
    from openfall.window import windows

    view = windows.WindowsWindow()
    handle = SimpleNamespace(ToInt32=lambda: 0)
    view.window = SimpleNamespace(native=SimpleNamespace(Handle=handle))
    view.requests = []
    for name, answer in (
        ("SetWindowPos", lambda _, place, *rest: view.requests.append(place)),
        ("GetWindowRect", lambda _: (100, 100, 900, 700)),
        ("IsWindowVisible", lambda _: True),
        ("IsIconic", lambda _: False),
    ):
        monkeypatch.setattr(windows.win32gui, name, answer)
    return view


@windows_only
def test_asks_again_until_the_window_is_really_above(view, monkeypatch):
    import win32con

    above, among = win32con.HWND_TOPMOST, win32con.HWND_NOTOPMOST
    answers = iter([False, False, True])
    monkeypatch.setattr(view, "_is_above_others", lambda: next(answers))
    view.pin(True)
    assert view.requests == [above, among, above, among, above]

    view.requests.clear()
    monkeypatch.setattr(view, "_is_above_others", lambda: False)
    view.pin(True)
    assert view.requests[-1] == above and len(view.requests) < 20


@windows_only
def test_a_pinned_window_makes_room_only_where_it_is_in_the_way(view, monkeypatch):
    import win32con

    monkeypatch.setattr(view, "_is_above_others", lambda: True)
    above, among, bottom = (
        win32con.HWND_TOPMOST, win32con.HWND_NOTOPMOST, win32con.HWND_BOTTOM
    )

    def after(change, *arguments):
        view.requests.clear()
        change(*arguments)
        return view.requests[-1:]

    assert after(view.step_aside, 200, 200) == []  # Not pinned
    assert after(view.pin, True) == [above]
    assert after(view.step_aside, 200, 200) == []  # A person clicks, from a phone
    assert after(view.working, True) == [above]
    assert after(view.step_aside, 50, 50) == []
    assert after(view.step_aside, 200, 200) == [bottom]
    assert after(view.attention, True) == [above]
    assert after(view.attention, False) == [among]
    assert after(view.step_aside, 200, 200) == [bottom]
    assert after(view.working, False) == [above]
    assert after(view.pin, False) == [among]
