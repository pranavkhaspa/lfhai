#!/usr/bin/env bash
# Fallback launcher: run the desktop app from source (no PyInstaller build).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
VENV="${LFHAI_VENV:-$HOME/.lfhai/venv}"
if [[ -x "$VENV/bin/python" ]]; then
  exec "$VENV/bin/python" -m lfhai.desktop "$@"
fi
exec python3 -m lfhai.desktop "$@"
