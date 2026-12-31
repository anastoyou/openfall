"""Start OpenFall.

openfall            the app
openfall mcp        its tools for another AI program, over the Model Context Protocol
openfall doctor     what works on this computer, and what is missing
openfall quit       close the running app
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from logging.handlers import RotatingFileHandler

from . import __version__
from .core.config import data_dir


def _log_to_file(name: str) -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[
            RotatingFileHandler(
                data_dir() / name, maxBytes=1_000_000, backupCount=2, encoding="utf-8"
            )
        ],
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    # At INFO level this logger writes connection addresses, which contain the token.
    logging.getLogger("uvicorn.error").setLevel(logging.WARNING)


def run_app(in_browser: bool, debug: bool, hidden: bool = False) -> int:
    from . import hotkey, window
    from .desktop import desktop
    from .instance import Instance
    from .server import LocalServer, Service

    _log_to_file("openfall.log")
    instance = Instance()
    if not instance.claim():
        if hidden:
            return 0  # Nobody asked to see it
        return 0 if instance.ask("show") else 1
    desktop.prepare()
    view = window.create(in_browser)
    desktop.step_aside = view.step_aside
    server = LocalServer(Service(view), phone=True)
    view.send = server.send
    server.start()
    instance.publish(server.port, server.service.token)
    hotkey.watch(server.stop_task)
    try:
        view.run(server.new_url, debug, hidden)
    finally:
        server.close()
        instance.release()
    return 0


def run_mcp() -> int:
    from . import mcp
    from .core.registry import ToolRegistry
    from .desktop import desktop
    from .tools import browser

    _log_to_file("mcp.log")
    browser.profile = "browser-mcp"
    desktop.prepare()
    registry = ToolRegistry()
    registry.load_package("openfall.tools")
    plugins = data_dir() / "plugins"
    if plugins.is_dir():
        registry.load_plugins(plugins)
    try:
        asyncio.run(mcp.serve_stdio(registry))
    finally:
        registry.close()
    return 0


def run_doctor() -> int:
    from . import tailscale, tunnel
    from .brain import claude_code, engines
    from .core.config import Settings, resource
    from .core.errors import AgentError
    from .core.registry import ToolError
    from .desktop import desktop

    def line(ok: bool, name: str, details: object) -> None:
        print(f"[{'ok' if ok else '--'}] {name}: {details}")

    print(f"OpenFall {__version__} on {desktop.name}, data in {data_dir()}")
    program = claude_code.find_program()
    line(bool(program), "Claude Code", program or "not installed")
    try:
        engine = asyncio.run(engines.choose(Settings.load())).describe()
        line(True, "AI", f"{engine['label']} {engine['model']}".strip())
    except AgentError as exc:
        line(False, "AI", exc)
    for name, check in (
        ("Windows", lambda: f"{len(desktop.windows())} open"),
        ("Mouse", desktop.cursor),
        ("Apps", lambda: f"{len(desktop.apps())} found"),
        ("Volume", lambda: f"{desktop.volume()[0]}%"),
    ):
        try:
            line(True, name, check())
        except (ToolError, OSError) as exc:
            line(False, name, exc)
    for name, program, otherwise in (
        ("Tunnel", tunnel.program_name(), "downloaded when first used"),
        ("Tailscale", tailscale.program_name(), "built with Go when first used"),
    ):
        included = resource("bin", program)
        if not included.exists():
            line(True, name, otherwise)
            continue
        try:
            line(True, name, f"included, {desktop.program(str(included), '--version')}")
        except (ToolError, OSError) as exc:
            line(False, name, exc)
    try:
        import vosk  # noqa: F401
    except (ImportError, OSError) as exc:
        line(False, "Wake word", exc)
    else:
        line(True, "Wake word", "can be turned on in Settings")
    return 0


def finish_update() -> int:
    from . import update

    _log_to_file("update.log")
    return update.finish()


def main() -> int:
    if sys.argv[1:] == ["finish-update"]:  # Only started by the version before this one
        return finish_update()
    parser = argparse.ArgumentParser(
        prog="openfall", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = ("app", "mcp", "doctor", "quit")
    parser.add_argument("command", nargs="?", default="app", choices=commands)
    parser.add_argument("--browser", action="store_true", help="show it in a browser")
    parser.add_argument("--debug", action="store_true", help="show developer tools")
    parser.add_argument(
        "--hidden", action="store_true", help="start without opening the window"
    )
    parser.add_argument("--version", action="version", version=__version__)
    options = parser.parse_args()
    if options.command == "mcp":
        return run_mcp()
    if options.command == "doctor":
        return run_doctor()
    if options.command == "quit":
        from .instance import Instance

        return 0 if Instance().ask("quit") else 1
    return run_app(options.browser, options.debug, options.hidden)


if __name__ == "__main__":
    sys.exit(main())
