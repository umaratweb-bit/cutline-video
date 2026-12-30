#!/usr/bin/env bash
# Install Cutline into a local .venv, fetch the HyperFrames engine, and run doctor.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

say() { printf '==> %s\n' "$*"; }
warn() { printf 'cutline: %s\n' "$*" >&2; }

PY="${PYTHON:-python3}"
if ! command -v "$PY" >/dev/null 2>&1; then
  echo "cutline: python3 not found. Install Python 3.10 or newer." >&2
  exit 1
fi
if ! "$PY" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)'; then
  echo "cutline: Python 3.10 or newer is required (found $("$PY" --version 2>&1))." >&2
  exit 1
fi

if [ ! -x "$ROOT/.venv/bin/python" ]; then
  say "Creating .venv"
  "$PY" -m venv "$ROOT/.venv"
fi
VPY="$ROOT/.venv/bin/python"

say "Installing Cutline (editable) + numpy"
"$VPY" -m pip install --quiet --upgrade pip || warn "pip upgrade skipped"
"$VPY" -m pip install --quiet -e .
if [ "${CUTLINE_INSTALL_WHISPER:-0}" = "1" ]; then
  say "Installing faster-whisper (local transcription)"
  "$VPY" -m pip install --quiet -e ".[transcribe]"
fi

if command -v npm >/dev/null 2>&1; then
  say "Installing HyperFrames engine (npm install)"
  npm install --no-audit --no-fund --loglevel=error || \
    warn "npm install failed. Run 'npm install' manually to enable still-frame checks and rendering."
else
  warn "npm not found. Install Node.js 20+ and run 'npm install' to enable still-frame checks and rendering."
fi

for tool in ffmpeg ffprobe; do
  command -v "$tool" >/dev/null 2>&1 || warn "$tool not found on PATH. Install ffmpeg."
done

say "Checking the install (cutline doctor)"
"$ROOT/bin/cutline" doctor || true

cat <<'EOF'

Cutline is installed.

  ./bin/cutline doctor
  ./bin/cutline gaming sfx-pack
  ./bin/cutline gaming new ~/edits/my-short --video raw.mp4 --music track.mp3 --template bedwars
  .venv/bin/python examples/gaming-demo/make_demo.py --render

For local speech-to-text: CUTLINE_INSTALL_WHISPER=1 ./install.sh
For the browser / still-frame checks, make sure Chrome or Chromium is installed
(or run `npx playwright install chromium` and set CHROME_PATH).
EOF
