"""Which window is above which, without opening one."""

import sys
from types import SimpleNamespace
from typing import NamedTuple

import pytest

from openfall.window.macos import MacWindow

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Only for Windows")
linux_only = pytest.mark.skipif(sys.platform != "linux", reason="Only for Linux")
mac_only = pytest.mark.skipif(sys.platform != "darwin", reason="Only for macOS")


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


class Point(NamedTuple):
    x: float
    y: float


class Size(NamedTuple):
    width: float
    height: float


class Rect(NamedTuple):
    origin: Point
    size: Size


class MacNative:
    """The parts of an NSWindow that the small window needs."""

    def __init__(self):
        self.set = {
            "StyleMask": 15, "CollectionBehavior": 0, "SharingType": 1,
            "MinSize": Size(420, 520), "Title": "",
        }
        self.place = Rect(Point(100, 100), Size(1080, 760))
        self.minimized = False
        self.styleMask = lambda: self.set["StyleMask"]
        self.collectionBehavior = lambda: self.set["CollectionBehavior"]
        self.sharingType = lambda: self.set["SharingType"]
        self.minSize = lambda: self.set["MinSize"]
        self.isMiniaturized = lambda: self.minimized
        self.frame = lambda: self.place
        self.orderFrontRegardless = lambda: None

    def __getattr__(self, name):
        assert name.startswith("set") and name.endswith("_"), name
        return lambda value: self.set.update({name[3:-1]: value})

    def setFrame_display_(self, frame, display):
        self.place = Rect(Point(*frame[0]), Size(*frame[1]))

    def miniaturize_(self, sender):
        self.minimized = True

    def deminiaturize_(self, sender):
        self.minimized = False


@pytest.fixture
def mac(monkeypatch):
    # The second screen is to the left. The first has a menu bar and a Dock.
    screens = [
        SimpleNamespace(
            frame=lambda: Rect(Point(0, 0), Size(1440, 900)),
            visibleFrame=lambda: Rect(Point(0, 80), Size(1440, 795)),
        ),
        SimpleNamespace(
            frame=lambda: Rect(Point(-1000, 0), Size(1000, 800)),
            visibleFrame=lambda: Rect(Point(-1000, 0), Size(1000, 775)),
        ),
    ]
    monkeypatch.setattr(MacWindow, "_screens", staticmethod(lambda: screens))
    monkeypatch.setattr(MacWindow, "_run", lambda self, work: work())
    view = MacWindow()
    native = MacNative()
    view.window = SimpleNamespace(
        on_top=False, native=native, restore=lambda: native.deminiaturize_(None),
        show=lambda: None,
    )
    return view


def test_the_small_mac_window_and_back(mac):
    native = mac.window.native
    before = native.place, dict(native.set)
    mac.set_flyout(True)
    assert mac.flyout and mac.window.on_top
    # In the corner, 16 points from the edge and the Dock
    assert native.place == Rect(Point(1440 - 360 - 16, 96), Size(360, 84))
    assert native.set["StyleMask"] == 0 and native.set["SharingType"] == 0

    native.setFrame_display_(((-500, 300), (360, 84)), True)  # The user moves it
    mac.set_flyout(False)
    assert not mac.flyout and not mac.window.on_top
    assert native.set.pop("Title") == "OpenFall" and before[1].pop("Title") == ""
    assert (native.place, native.set) == before
    mac.set_flyout(True)
    assert native.place.origin == (-500, 300)


def test_the_small_mac_window_minimizes_again(mac):
    native = mac.window.native
    native.minimized = True  # As after starting with the computer
    mac.set_flyout(True)
    assert not native.minimized
    mac.attention(True)
    mac.set_flyout(False)
    assert not native.minimized  # The question has to be seen
    mac.attention(False)
    mac.set_flyout(True)
    mac.set_flyout(False)
    assert native.minimized


def test_the_small_mac_window_makes_room_for_a_click(mac):
    mac.set_flyout(True)
    native = mac.window.native
    corner = native.place
    mac.step_aside(100, 100)
    assert native.place == corner
    mac.step_aside(1200, 900 - 120)  # Counted from the top, inside of it
    assert native.place.origin == (corner.origin.x, 80 + 795 - 84 - 16)
    mac.step_aside(1200, 60)
    assert native.place == corner


def test_no_small_window_in_full_screen(mac):
    mac.window.native.set["StyleMask"] = 1 << 14 | 15
    mac.set_flyout(True)
    assert not mac.flyout and mac.window.native.place.size == (1080, 760)


@mac_only
def test_the_small_window_with_the_real_appkit():
    from AppKit import NSApplication, NSBackingStoreBuffered, NSScreen, NSWindow

    if not NSScreen.screens():
        pytest.skip("No screen")
    NSApplication.sharedApplication()
    native = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
        ((100, 100), (600, 550)), 15, NSBackingStoreBuffered, False
    )
    native.setReleasedWhenClosed_(False)
    view = MacWindow()
    view.window = SimpleNamespace(on_top=False, native=native)
    before = native.frame()
    view.set_flyout(True)
    assert tuple(native.frame().size) == (360, 84) and native.styleMask() == 0
    view.step_aside(*(int(value) for value in native.frame().origin))
    view.set_flyout(False)
    assert native.frame() == before and native.styleMask() == 15
    native.close()


class FakeX:
    """A window manager. Each window has a title, a place and whether it is above."""

    errors = (ConnectionError,)

    def __init__(self):
        self.root = SimpleNamespace(get_geometry=lambda: SimpleNamespace(height=800))
        self.above: set[int] = set()
        self.open: list = []
        self.asked: list = []

    def atom(self, name):
        return name

    def object(self, window):
        return window

    def windows(self):
        return self.open

    def get(self, window, name):
        if window is self.root:
            return {"_NET_SUPPORTED": ["_NET_WM_STATE_ABOVE"],
                    "_NET_WORKAREA": [0, 0, 1280, 800]}[name]
        return ["_NET_WM_STATE_ABOVE"] if window.id in self.above else None

    def ask(self, window, name, *data):
        self.asked.append((window.id, name))
        if name == "_NET_WM_STATE":
            (self.above.add if data[0] else self.above.discard)(window.id)

    def move(self, window, x, y, width, height):
        self.asked.append((window.id, x, y, width, height))


@pytest.fixture
def linux(monkeypatch):
    from openfall.desktop.base import Box, Window
    from openfall.window import x11

    monkeypatch.setattr(x11, "X11", FakeX)
    view = x11.X11Window()
    view._x.open = [
        Window(1, "OpenFall - releases - Mozilla Firefox", "firefox", Box(0, 0, 9, 9), 1),
        Window(2, "OpenFall — Mozilla Firefox", "firefox", Box(0, 0, 900, 700), 1),
        Window(3, "Notes", "notes", Box(0, 0, 900, 700), 1),
    ]
    return view


@linux_only
def test_the_browser_can_be_pinned_on_x11(linux):
    x = linux._x
    assert linux.can_pin
    x.open, tabs = [], x.open
    linux.pin(True)  # Before the page is open
    x.open = tabs[1:]
    linux.opened()
    assert x.above == {2}
    linux.working(True)
    assert not x.above
    linux.attention(True)
    assert x.above == {2}
    linux.attention(False)
    linux.working(False)
    assert x.above == {2}
    x.open = [tabs[2]]  # Another tab is shown now
    linux.pin(False)
    assert not x.above


@linux_only
def test_the_browsers_small_window_makes_room_for_a_click(linux):
    from openfall.desktop.base import Box, Window

    x = linux._x
    x.open.append(Window(4, "OpenFall", "chrome", Box(800, 600, 1180, 700), 1))
    x.above.add(4)
    linux.step_aside(10, 10)
    assert not x.asked
    linux.step_aside(900, 650)
    assert x.asked == [(4, 800, 32, 380, 100)]


@linux_only
def test_the_open_page_comes_to_the_front(linux, monkeypatch):
    pages = []
    monkeypatch.setattr(linux, "_open", lambda: pages.append("new"))
    linux.show()
    assert pages == ["new"]
    linux.has_page = lambda: True
    linux.show()
    assert pages == ["new"] and linux._x.asked[-1][1] == "_NET_ACTIVE_WINDOW"
    linux._x.windows = lambda: (_ for _ in ()).throw(ConnectionError())
    linux.show()
    assert pages == ["new", "new"]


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
