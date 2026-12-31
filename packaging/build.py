"""Build the app for the system this runs on. The files to share appear in dist/.

Needs Go, for the program in helper/.

Run: uv run --group package python packaging/build.py
"""

from __future__ import annotations

import platform
import shutil
import subprocess
import sys
import sysconfig
import time
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from openfall import __version__, tailscale, tunnel  # noqa: E402

BUILD, DIST = ROOT / "build", ROOT / "dist"
BIN = ROOT / "openfall" / "bin"
WINDOWS, MACOS = sys.platform == "win32", sys.platform == "darwin"
ARM = platform.machine().lower() in ("arm64", "aarch64")
LICENSE_FILES = ("LICEN", "COPYING", "NOTICE")
DESKTOP_ENTRY = """[Desktop Entry]
Type=Application
Name=OpenFall
Comment=Tell your computer what to do
Exec=/opt/openfall/openfall
Icon=/opt/openfall/_internal/openfall/web/icon.png
Categories=Utility;
Terminal=false
"""
CONTROL = """Package: openfall
Version: {version}
Architecture: {machine}
Maintainer: OpenFall contributors <noreply@github.com>
Depends: libasound2t64 | libasound2
Recommends: at-spi2-core, xdg-utils
Section: utils
Priority: optional
Homepage: https://github.com/anastoyou/openfall
Description: Voice and chat assistant that operates your computer
"""


def run(*command: str | Path) -> None:
    print("+", *command, flush=True)
    subprocess.run([str(part) for part in command], cwd=ROOT, check=True)


def go_licenses() -> list[str]:
    """Those of Tailscale and of the other Go code in the helper."""
    template = "{{with .Module}}{{.Path}} {{.Version}}|{{.Dir}}{{end}}"
    rows = subprocess.run(
        ["go", "list", "-deps", "-f", template, "."], cwd=ROOT / "helper", check=True,
        capture_output=True, encoding="utf-8",
    ).stdout.splitlines()
    parts = []
    for row in sorted({row for row in rows if "|" in row}):
        name, folder = row.split("|", 1)
        if Path(folder) == ROOT / "helper":
            continue
        texts = [
            file.read_text("utf-8", errors="replace")
            for file in sorted(Path(folder).iterdir())
            if file.is_file() and file.name.upper().startswith(LICENSE_FILES)
        ]
        if not texts:
            sys.exit(f"{name} has no licence file")
        parts.append("\n".join([name, *texts]))
    go = subprocess.run(
        ["go", "env", "GOROOT"], check=True, capture_output=True, encoding="utf-8"
    ).stdout.strip()
    return [*parts, "Go\n" + (Path(go) / "LICENSE").read_text("utf-8")]


def write_licenses(path: Path) -> None:
    """The licences of everything that is packed into the app."""
    parts = [
        "OpenFall is made with the work of others. Their licences follow.\n\n"
        f"cloudflared {tunnel.VERSION}, Apache License 2.0\n"
        "https://github.com/cloudflare/cloudflared\n"
        "http://www.apache.org/licenses/LICENSE-2.0\n",
        *go_licenses(),
    ]
    found = {item.metadata["Name"]: item for item in metadata.distributions()}
    for name in sorted(found, key=str.lower):
        item = found[name]
        info = item.metadata
        title = info.get("License-Expression") or info.get("License") or ""
        classes = [
            row.split("::")[-1].strip()
            for row in info.get_all("Classifier", [])
            if row.startswith("License")
        ]
        links = info.get_all("Project-URL", []) or [info.get("Home-page") or ""]
        text = [f"{name} {item.version}, {title.splitlines()[0] if title else classes}"]
        text += [link.split(",")[-1].strip() for link in links[:1]]
        for file in item.files or []:
            is_text = file.name.upper().startswith(LICENSE_FILES)
            if is_text and Path(item.locate_file(file)).is_file():
                text.append(
                    Path(item.locate_file(file)).read_text("utf-8", errors="replace")
                )
        parts.append("\n".join(text))
    path.parent.mkdir(exist_ok=True)
    path.write_text(f"\n{'=' * 80}\n".join(parts), encoding="utf-8")


def add_sound_library() -> None:
    """Linux has no sound library in Python packages, so take the build system's."""
    folder = Path("/usr/lib") / sysconfig.get_config_var("MULTIARCH")
    source = folder / "libportaudio.so.2"
    if not source.exists():
        sys.exit("Install the package libportaudio2 first.")
    shutil.copy(source.resolve(), BIN / source.name)


def pack_windows() -> None:
    shutil.make_archive(str(DIST / "OpenFall-windows"), "zip", DIST, "OpenFall")
    folders = [Path(r"C:\Program Files (x86)"), Path(r"C:\Program Files")]
    compilers = [file for path in folders for file in path.glob(r"Inno Setup *\ISCC.exe")]
    if compilers:
        run(compilers[0], "/Q", f"/DVersion={__version__}", "packaging/windows.iss")
    else:
        print("Inno Setup is not installed, so there is only the zip file.")


def pack_macos() -> None:
    folder = BUILD / "dmg"
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    run("cp", "-R", DIST / "OpenFall.app", folder)
    (folder / "Applications").symlink_to("/Applications")
    kind = "apple-silicon" if ARM else "intel"
    image = DIST / f"OpenFall-macos-{kind}.dmg"
    command = (
        "hdiutil", "create", "-volname", "OpenFall", "-srcfolder", folder, "-ov",
        "-format", "UDZO", image,
    )
    for _ in range(4):
        try:
            return run(*command)
        except subprocess.CalledProcessError:
            time.sleep(10)  # "Resource busy", while macOS still scans the new files
    run(*command)


def pack_linux() -> None:
    kind = "arm64" if ARM else "amd64"
    name = f"OpenFall-linux-{kind}"
    run("tar", "-czf", DIST / f"{name}.tar.gz", "-C", DIST, "openfall")
    root = BUILD / "deb"
    shutil.rmtree(root, ignore_errors=True)
    for folder in ("DEBIAN", "opt", "usr/bin", "usr/share/applications"):
        (root / folder).mkdir(parents=True)
    shutil.copytree(DIST / "openfall", root / "opt/openfall", symlinks=True)
    (root / "usr/bin/openfall").symlink_to("/opt/openfall/openfall")
    (root / "usr/share/applications/openfall.desktop").write_text(DESKTOP_ENTRY)
    control = CONTROL.format(version=__version__, machine=kind)
    (root / "DEBIAN/control").write_text(control)
    package = DIST / f"{name}.deb"
    run("dpkg-deb", "--root-owner-group", "-Zxz", "--build", root, package)


def main() -> None:
    shutil.rmtree(DIST, ignore_errors=True)
    shutil.rmtree(BIN, ignore_errors=True)
    tunnel.download(BIN)
    tailscale.build(BIN)
    if not WINDOWS and not MACOS:
        add_sound_library()
    write_licenses(BUILD / "THIRD-PARTY-LICENSES.txt")
    run(sys.executable, "-m", "PyInstaller", "--noconfirm", "packaging/openfall.spec")
    for file in DIST.rglob("flac-linux-*"):
        file.chmod(0o755)
    (pack_windows if WINDOWS else pack_macos if MACOS else pack_linux)()
    shutil.rmtree(BIN)  # Only for the package. The source code uses its own download
    for file in sorted(DIST.iterdir()):
        if file.is_file():
            print(f"{file.stat().st_size / 1e6:6.1f} MB  {file}")


if __name__ == "__main__":
    main()
