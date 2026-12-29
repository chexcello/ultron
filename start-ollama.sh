#!/usr/bin/env bash

# Start a local Ollama server when the CLI is installed and the configured
# endpoint is a local address. Remote/custom endpoints are left alone.
ultron_start_ollama() {
  local python_bin="$1"
  local base_url="${ULTRON_OLLAMA_URL:-http://localhost:11434}"
  base_url="${base_url%/}"

  if "$python_bin" -c 'import sys, urllib.request; urllib.request.urlopen(sys.argv[1] + "/api/tags", timeout=1)' "$base_url" >/dev/null 2>&1; then
    echo "[ultron] Ollama server is already running at $base_url."
    return 0
  fi

  case "$base_url" in
    http://localhost|http://localhost:*|http://127.0.0.1|http://127.0.0.1:*|http://\[::1\]|http://\[::1\]:*) ;;
    *)
      echo "[NOTE] Ollama is not reachable at $base_url. This is not a local URL, so ultron will not start a server."
      return 0
      ;;
  esac

  if ! command -v ollama >/dev/null 2>&1; then
    echo "[NOTE] Ollama CLI not found in PATH. Install Ollama to use local models."
    return 0
  fi

  echo "[ultron] Starting Ollama server..."
  export OLLAMA_KEEP_ALIVE="${OLLAMA_KEEP_ALIVE:-30m}"
  export OLLAMA_NUM_PARALLEL="${OLLAMA_NUM_PARALLEL:-1}"
  export OLLAMA_VULKAN="${OLLAMA_VULKAN:-1}"
  local log_dir="${XDG_CACHE_HOME:-$HOME/.cache}/ultron"
  mkdir -p "$log_dir"
  nohup ollama serve >> "$log_dir/ollama.log" 2>&1 </dev/null &

  for _ in {1..30}; do
    if "$python_bin" -c 'import sys, urllib.request; urllib.request.urlopen(sys.argv[1] + "/api/tags", timeout=1)' "$base_url" >/dev/null 2>&1; then
      echo "[ultron] Ollama server is ready."
      return 0
    fi
    sleep 1
  done

  echo "[NOTE] Ollama did not respond at $base_url. Check $log_dir/ollama.log"
  return 0
}
