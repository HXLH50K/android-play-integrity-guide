#!/usr/bin/env sh
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
TOOL="$SCRIPT_DIR/scripts/pi_tool.py"

if command -v python3 >/dev/null 2>&1; then
    exec python3 "$TOOL" "$@"
elif command -v python >/dev/null 2>&1; then
    exec python "$TOOL" "$@"
else
    echo "[ERR] Python 3 not found in PATH. Please install Python 3.8+." >&2
    exit 1
fi
