# What PyInstaller puts into the app. Use packaging/build.py, which prepares the rest.
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_dynamic_libs, collect_submodules

ROOT = Path(SPECPATH).parent
WINDOWS, MACOS = sys.platform == "win32", sys.platform == "darwin"
SYSTEMS = {"win32": "windows", "darwin": "macos", "linux": "linux"}

sys.path.insert(0, str(ROOT))
from openfall import __version__  # noqa: E402


def wanted(module):
    """Leave out the parts for other systems, which cannot be loaded here."""
    parts = module.split(".")
    others = {name for system, name in SYSTEMS.items() if system != sys.platform}
    if not WINDOWS and not MACOS:
        others -= {"x11"}
    elif parts[-1] == "x11":
        return False
    return not (parts[1:2] in (["desktop"], ["window"]) and parts[-1] in others)


analysis = Analysis(
    [str(ROOT / "packaging" / "main.py")],
    pathex=[str(ROOT)],
    datas=[
        (str(ROOT / "openfall" / "web"), "openfall/web"),
        (str(ROOT / "LICENSE"), "."),
        (str(ROOT / "build" / "THIRD-PARTY-LICENSES.txt"), "."),
    ],
    # cloudflared, the helper with Tailscale, and on Linux the sound library. Vosk is for "Hey OpenFall".
    binaries=[
        *((str(file), "openfall/bin") for file in (ROOT / "openfall" / "bin").iterdir()),
        *collect_dynamic_libs("vosk", search_patterns=["*.dll", "*.dyld", "*.so"]),
    ],
    hiddenimports=collect_submodules("openfall", filter=wanted),
    excludes=["tkinter", "matplotlib", "numpy", "pytest", "IPython"],
)
# ALSA loads plugins from the system's own folder, so the system's version has to be used.
analysis.binaries = [item for item in analysis.binaries if "libasound" not in item[0]]
archive = PYZ(analysis.pure)
icon = {"win32": ROOT / "openfall/web/icon.ico", "darwin": ROOT / "packaging/icon.icns"}
options = {
    "exclude_binaries": True,
    "upx": False,
    "icon": str(icon[sys.platform]) if sys.platform in icon else None,
}
programs = [
    EXE(
        archive, analysis.scripts, console=False,
        name="OpenFall" if WINDOWS or MACOS else "openfall", **options,
    )
]
if WINDOWS or MACOS:
    # The same app for a terminal: `openfall-cli mcp`, `openfall-cli doctor`
    programs.append(
        EXE(archive, analysis.scripts, console=True, name="openfall-cli", **options)
    )
folder = COLLECT(
    *programs, analysis.binaries, analysis.datas, upx=False,
    name="OpenFall" if WINDOWS or MACOS else "openfall",
)
if MACOS:
    BUNDLE(
        folder,
        name="OpenFall.app",
        icon=str(icon["darwin"]),
        bundle_identifier="io.github.openfall",
        version=__version__,
        info_plist={
            "CFBundleExecutable": "OpenFall",
            "LSBackgroundOnly": False,
            "LSMinimumSystemVersion": "14.0",
            "NSHighResolutionCapable": True,
            "NSMicrophoneUsageDescription": "OpenFall listens when you speak to it.",
            "NSAppleEventsUsageDescription": "OpenFall controls apps when you ask it to.",
        },
    )
