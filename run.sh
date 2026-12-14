#!/usr/bin/env bash
set -euo pipefail

WORKSPACE_ROOT="$(pwd -P)"
export ULTRON_WORKSPACE_ROOT="${ULTRON_WORKSPACE_ROOT:-$WORKSPACE_ROOT}"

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

if ! .venv/bin/python -c "import docx" >/dev/null 2>&1; then
  echo "[ultron] Installing document formatting support..."
  .venv/bin/pip install --quiet -r requirements.txt
fi

source "$SCRIPT_DIR/start-ollama.sh"
ultron_start_ollama "$PYTHON_BIN"

echo "[ultron] Starting application at http://localhost:5000"
exec .venv/bin/python app.py
