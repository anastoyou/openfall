"""Start the app from its source code without a terminal. start.bat uses this on Windows.

The pythonw.exe that uv puts into .venv can be a console program. It opens an empty
terminal, and closing that would close OpenFall too. So this uses the pythonw.exe of Python
itself, and tells it about .venv the way Python's own multiprocessing does.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def start(*arguments: str) -> subprocess.Popen:
    program = Path(sys._base_executable).with_name("pythonw.exe")
    env = {**os.environ, "__PYVENV_LAUNCHER__": sys.executable}
    return subprocess.Popen([program, *arguments], env=env)


if __name__ == "__main__":
    start("-P", "-m", "openfall", *sys.argv[1:])
