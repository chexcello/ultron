#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

echo "========================================================"
echo "  ULTRON — Local-First AI Assistant for Everyday Hardware"
echo "========================================================"

PYTHON_BIN="python3"
if ! command -v python3 &>/dev/null; then
  if command -v python &>/dev/null; then
    PYTHON_BIN="python"
  else
    echo "[ERROR] Python 3 was not found. Please install Python 3.10+."
    exit 1
  fi
fi

if [ ! -d .venv ]; then
  echo "[ultron] Creating local virtual environment..."
  "$PYTHON_BIN" -m venv .venv
  .venv/bin/pip install --quiet --upgrade pip
  .venv/bin/pip install --quiet -r requirements.txt
fi

if ! .venv/bin/python -c "import docx, fitz" >/dev/null 2>&1; then
  echo "[ultron] Installing document and OCR support..."
  .venv/bin/pip install --quiet -r requirements.txt
fi

# Audio transcription (whisper.cpp) and image generation (stable-diffusion.cpp)
# are optional local programs. They are never required to start the app.
ENGINES_DIR="${ULTRON_ENGINES_DIR:-$SCRIPT_DIR/instance/engines}"
if [ ! -x "$ENGINES_DIR/whisper.cpp/whisper-cli" ] && ! command -v whisper-cli >/dev/null 2>&1; then
  echo "[ultron] Audio tab: whisper.cpp is not installed. Install it with: ./scripts/install-engines.sh whisper"
fi
if [ ! -x "$ENGINES_DIR/stable-diffusion.cpp/sd-cli" ] && ! command -v sd-cli >/dev/null 2>&1; then
  echo "[ultron] Image tab: stable-diffusion.cpp is not installed. Install it with: ./scripts/install-engines.sh sd"
fi

source "$SCRIPT_DIR/start-ollama.sh"
ultron_start_ollama "$PYTHON_BIN"

echo "[ultron] Starting application at http://localhost:5000"
exec .venv/bin/python app.py
