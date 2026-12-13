#!/usr/bin/env bash
# Build the lfhai desktop application for Linux.
# Produces dist/lfhai-desktop (single-file) plus a menu entry + launcher.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
SPEC="$ROOT/packaging/desktop/lfhai-desktop.spec"
OUT="$ROOT/dist"
PY="${PYTHON:-python3}"

echo ">> building single-file app with PyInstaller"
"$PY" -m PyInstaller --noconfirm --clean --distpath "$OUT" --workpath "$OUT/build" "$SPEC"

BIN="$OUT/lfhai-desktop"
chmod +x "$BIN"

# Launcher + .desktop entry
mkdir -p "$OUT/lfhai-desktop-app"
cp "$BIN" "$OUT/lfhai-desktop-app/"
cp "$ROOT/packaging/desktop/lfhai-desktop.desktop" "$OUT/lfhai-desktop-app/"

echo ">> done: $BIN"
"$BIN" --selftest || echo "(selftest needs a running hub; skipped/failed non-fatally)"
