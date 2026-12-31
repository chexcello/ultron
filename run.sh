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

# Audio transcription is optional: a failed install must not stop the app.
if ! .venv/bin/python -c "import faster_whisper, av; assert int(av.__version__.split('.')[0]) < 19" >/dev/null 2>&1; then
  echo "[ultron] Installing audio transcription support (faster-whisper)..."
  .venv/bin/pip install --quiet "faster-whisper>=1.1,<2" "av>=11,<19" \
    || echo "[ultron] Could not install faster-whisper; the Audio tab will be unavailable."
fi

# NVIDIA GPU: faster-whisper needs the CUDA 12 cuBLAS and cuDNN 9 libraries to
# transcribe on the GPU. They are installed into the virtual environment once
# (about 1.5 GB). Set ULTRON_SKIP_CUDA=1 to stay on the CPU.
if [ "${ULTRON_SKIP_CUDA:-0}" != "1" ] && command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi -L >/dev/null 2>&1 \
   && .venv/bin/python -c "import faster_whisper" >/dev/null 2>&1; then
  if ! .venv/bin/python -c "import nvidia.cublas, nvidia.cudnn" >/dev/null 2>&1; then
    echo "[ultron] NVIDIA GPU found: installing CUDA libraries for GPU audio transcription..."
    .venv/bin/pip install --quiet "nvidia-cublas-cu12" "nvidia-cudnn-cu12>=9,<10" \
      || echo "[ultron] Could not install the CUDA libraries; audio transcription will use the CPU."
  fi
  CUDA_LIBS="$(.venv/bin/python - <<'PY' 2>/dev/null || true
import glob, os, sys
dirs = []
for base in sys.path:
    dirs += sorted(glob.glob(os.path.join(base, "nvidia", "*", "lib")))
print(":".join(dict.fromkeys(d for d in dirs if os.path.isdir(d))))
PY
)"
  if [ -n "$CUDA_LIBS" ]; then
    export LD_LIBRARY_PATH="$CUDA_LIBS${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
  fi
fi

# Image generation (stable-diffusion.cpp) is an optional local program. It is
# never required to start the app.
ENGINES_DIR="${ULTRON_ENGINES_DIR:-$SCRIPT_DIR/instance/engines}"
if [ ! -x "$ENGINES_DIR/stable-diffusion.cpp/sd-cli" ] && ! command -v sd-cli >/dev/null 2>&1; then
  echo "[ultron] Image tab: stable-diffusion.cpp is not installed. Install it with: ./scripts/install-engines.sh"
elif [ -f "$ENGINES_DIR/stable-diffusion.cpp/sd-cli" ] && command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi -L >/dev/null 2>&1 \
     && ! grep -qs '"backend": "\(cuda\|vulkan\)"' "$ENGINES_DIR/stable-diffusion.cpp/build-info.json"; then
  echo "[ultron] Image tab: the installed stable-diffusion.cpp runs on the CPU. For your NVIDIA GPU, rerun: ./scripts/install-engines.sh"
fi

source "$SCRIPT_DIR/start-ollama.sh"
ultron_start_ollama "$PYTHON_BIN"

echo "[ultron] Starting application at http://localhost:5000"
exec .venv/bin/python app.py
