#!/usr/bin/env bash
set -euo pipefail

WORKING_DIR="$PWD"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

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
fi

if ! .venv/bin/python -c "import flask" >/dev/null 2>&1; then
  echo "[ultron] Installing application dependencies..."
  .venv/bin/pip install --quiet --upgrade pip
  .venv/bin/pip install --quiet -r requirements.txt
fi

if command -v ollama &>/dev/null; then
  echo "[ultron] Ollama CLI detected."
else
  echo "[NOTE] Ollama CLI not found in PATH. Ensure Ollama is running at http://localhost:11434"
fi

cd "$WORKING_DIR"
exec "$SCRIPT_DIR/.venv/bin/python" "$SCRIPT_DIR/agent.py" "$@"
