#!/usr/bin/env bash
# Install the lfhai desktop app for the current user (Linux).
#   - copies the single-file binary to ~/.local/bin/lfhai-desktop
#   - installs a .desktop menu entry
# Expects dist/lfhai-desktop to exist (run build-linux.sh first); otherwise
# falls back to the source launcher.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
BIN_DIR="$HOME/.local/bin"
APP_DIR="$HOME/.local/share/applications"
mkdir -p "$BIN_DIR" "$APP_DIR"

if [[ -x "$ROOT/dist/lfhai-desktop" ]]; then
  install -m755 "$ROOT/dist/lfhai-desktop" "$BIN_DIR/lfhai-desktop"
  echo "installed binary -> $BIN_DIR/lfhai-desktop"
else
  install -m755 "$ROOT/packaging/desktop/run-lfhai-desktop.sh" "$BIN_DIR/lfhai-desktop"
  echo "installed source launcher -> $BIN_DIR/lfhai-desktop"
fi

sed "s|^Exec=lfhai-desktop|Exec=$BIN_DIR/lfhai-desktop|" \
  "$ROOT/packaging/desktop/lfhai-desktop.desktop" > "$APP_DIR/lfhai-desktop.desktop"
echo "installed menu entry -> $APP_DIR/lfhai-desktop.desktop"
echo "run with: lfhai-desktop"
