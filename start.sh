#!/bin/sh
# Start OpenFall from this folder on macOS or Linux. The first start sets everything up,
# also Python. Nothing is installed outside this folder, except uv's cache.
set -e
cd "$(dirname "$0")"

uv=.tools/uv
if [ ! -x "$uv" ]; then
    uv=$(command -v uv || true)
fi
if [ -z "$uv" ]; then
    echo "Setting up OpenFall. This happens once and takes a few minutes..."
    case "$(uname -s) $(uname -m)" in
        "Darwin arm64") system=aarch64-apple-darwin ;;
        "Darwin x86_64") system=x86_64-apple-darwin ;;
        "Linux x86_64") system=x86_64-unknown-linux-gnu ;;
        "Linux aarch64") system=aarch64-unknown-linux-gnu ;;
        *) echo "This system is not supported: $(uname -a)"; exit 1 ;;
    esac
    mkdir -p .tools
    curl -fL --retry 3 -o .tools/uv.tar.gz \
        "https://github.com/astral-sh/uv/releases/latest/download/uv-$system.tar.gz"
    tar --no-same-owner -xzf .tools/uv.tar.gz -C .tools --strip-components 1
    rm .tools/uv.tar.gz
    uv=.tools/uv
fi

unset UV_PYTHON_PREFERENCE  # It would contradict --managed-python
# Quick when nothing has changed.
"$uv" sync --quiet --frozen --no-dev --inexact --managed-python
exec .venv/bin/python -m openfall "$@"
