#!/bin/sh
# Installs NocoBoard for the current user on Ubuntu (or any Linux with systemd and a desktop):
#   - copies the app to ~/.local/share/nocoboard/app
#   - adds a "NocoBoard" launcher to the app menu and a `nocoboard` command
#   - runs the board as a per-user service that starts at login (systemd --user)
# No root needed. Run again to update. Remove with: nocoboard uninstall
#
#   From a clone:   ./install.sh
#   Without a clone: curl -fsSL https://raw.githubusercontent.com/mhhasani/nocoboard/main/install.sh | sh
set -eu

REPO_TARBALL="https://github.com/mhhasani/nocoboard/archive/refs/heads/main.tar.gz"
PORT="${NOCOBOARD_PORT:-47330}"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}/nocoboard"
APP="$DATA/app"
BIN="$HOME/.local/bin"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"

say() { printf '\033[1;35m›\033[0m %s\n' "$*"; }
die() { printf '\033[1;31m✗\033[0m %s\n' "$*" >&2; exit 1; }

# 1. A Python 3.11+ interpreter (Ubuntu 24.04 ships 3.12; on 22.04: sudo apt install python3.11).
PY=""
for candidate in python3.13 python3.12 python3.11 python3; do
  if command -v "$candidate" >/dev/null 2>&1 &&
     "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
    PY="$(command -v "$candidate")"; break
  fi
done
[ -n "$PY" ] || die "NocoBoard needs Python 3.11 or newer. On Ubuntu 22.04 run: sudo apt install python3.11"

# 2. The source: this folder when run from a clone, otherwise the latest release tarball.
SRC="$(cd "$(dirname "$0")" 2>/dev/null && pwd || true)"
if [ -z "$SRC" ] || [ ! -f "$SRC/board.py" ]; then
  command -v curl >/dev/null 2>&1 || die "curl is required to download NocoBoard."
  TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
  say "Downloading NocoBoard"
  curl -fsSL "$REPO_TARBALL" | tar -xz -C "$TMP"
  SRC="$(find "$TMP" -maxdepth 1 -mindepth 1 -type d | head -n 1)"
  FROM_CLONE=""
else
  FROM_CLONE="$SRC"
fi

# 3. Copy the app (your settings live in ~/.config/nocoboard and are never touched).
say "Installing to $APP"
mkdir -p "$APP"
( cd "$SRC" && tar --exclude=.git --exclude=__pycache__ -cf - . ) | ( cd "$APP" && tar -xf - )
chmod +x "$APP/nocoboard"

# 4. The `nocoboard` command.
mkdir -p "$BIN"
ln -sf "$APP/nocoboard" "$BIN/nocoboard"

# 5. App-menu launcher.
# On Wayland, Chrome ignores --class for --app windows and names them chrome-<host>__<path>-<profile>;
# X11 windows keep the class "nocoboard", which already matches this file's name.
WM_CLASS=nocoboard
if command -v google-chrome >/dev/null 2>&1 || command -v google-chrome-stable >/dev/null 2>&1; then
  WM_CLASS="chrome-127.0.0.1__-Default"
fi
mkdir -p "$DATA/../applications"
cat > "$DATA/../applications/nocoboard.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=NocoBoard
Comment=Your NocoDB tasks as a board
Exec=$APP/nocoboard open
Icon=$APP/assets/icon.svg
Terminal=false
SingleMainWindow=true
Categories=Office;ProjectManagement;
StartupWMClass=$WM_CLASS
EOF
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$DATA/../applications" 2>/dev/null || true

# 6. Background service that starts at login; falls back to on-demand start without systemd.
if command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1; then
  mkdir -p "$UNIT_DIR"
  cat > "$UNIT_DIR/nocoboard.service" <<EOF
[Unit]
Description=NocoBoard (local task board)

[Service]
Environment=NOCOBOARD_PORT=$PORT
ExecStart=$PY -B $APP/board.py --port $PORT
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
EOF
  systemctl --user daemon-reload
  systemctl --user enable nocoboard.service >/dev/null 2>&1
  # A board started by hand (./start.sh) on the same port would block the service: hand the port over.
  holder="$(ss -ltnpH "sport = :$PORT" 2>/dev/null | grep -o 'pid=[0-9]*' | head -n 1 | cut -d= -f2)"
  if [ -n "$holder" ] && tr '\0' ' ' < "/proc/$holder/cmdline" 2>/dev/null | grep -q 'board\.py'; then
    say "Stopping the board already running on port $PORT (the service replaces it)"
    kill "$holder"; sleep 1
  fi
  systemctl --user restart nocoboard.service
  say "Service running (starts at login)"
else
  say "No systemd user session; 'nocoboard open' will start the board when needed"
fi
printf 'PY=%s\nPORT=%s\nSRC=%s\n' "$PY" "$PORT" "$FROM_CLONE" > "$DATA/env"

say "Done. Open NocoBoard from the app menu, or run: nocoboard open"
case ":$PATH:" in *":$BIN:"*) ;; *) say "Add $BIN to PATH to use the nocoboard command." ;; esac
