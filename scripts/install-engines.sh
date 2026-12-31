#!/usr/bin/env bash
# Build ULTRON's local inference engines from their official sources:
#
#   whisper.cpp           https://github.com/ggml-org/whisper.cpp       -> whisper-cli
#   stable-diffusion.cpp  https://github.com/leejet/stable-diffusion.cpp -> sd-cli
#
# whisper.cpp is built from source (a few minutes), CPU-only and tuned for the
# CPU of this machine (GGML_NATIVE), so it also runs on older processors.
#
# stable-diffusion.cpp is a much larger project. On Linux x86_64 and Apple
# Silicon Macs the official prebuilt CPU release is used: it is checked
# against its SHA-256 and picks the best code path for the CPU at runtime
# (from SSE4.2 machines up). Elsewhere, or when the prebuilt program does not
# run (for example an older Linux), it is built from source, which can take
# a long time on older machines. Set ULTRON_SD_FROM_SOURCE=1 to always build.
#
# Each program goes into its own folder, instance/engines/whisper.cpp and
# instance/engines/stable-diffusion.cpp, where ULTRON looks for them. (ggml
# programs load backend libraries from their own folder, so the two engines
# must not share one.) No models are downloaded here: install models from Settings.
#
# Usage: scripts/install-engines.sh [all|whisper|sd]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
ENGINES_DIR="${ULTRON_ENGINES_DIR:-$ROOT_DIR/instance/engines}"
SRC_DIR="$ENGINES_DIR/src"

# Pinned, tested versions. Override to try another release.
WHISPER_REPO="https://github.com/ggml-org/whisper.cpp.git"
WHISPER_REF="${ULTRON_WHISPER_REF:-v1.9.6}"
SD_REPO="https://github.com/leejet/stable-diffusion.cpp.git"
SD_REF="${ULTRON_SD_REF:-master-1352-400a530}"
SD_RELEASE_URL="https://github.com/leejet/stable-diffusion.cpp/releases/download/master-1352-400a530"
SD_LINUX_X64_ZIP="sd-master-400a530-bin-Linux-Ubuntu-24.04-x86_64.zip"
SD_LINUX_X64_SHA256="d4ea6a1a1e3d98ae55efb136ea62c1e86406547896766fc14dd75cc75e9393dd"
SD_MACOS_ARM64_ZIP="sd-master-400a530-bin-Darwin-macOS-26.7.3-arm64.zip"
SD_MACOS_ARM64_SHA256="102e391f5a3cebfba1c31aa78d00bf3f26a6f5fcb013e5100797234af396a904"

TARGET="${1:-all}"
case "$TARGET" in
  all|whisper|sd) ;;
  *) echo "Usage: $0 [all|whisper|sd]" >&2; exit 2 ;;
esac

log() { echo "[ultron-engines] $*"; }
fail() { echo "[ultron-engines] ERROR: $*" >&2; exit 1; }

command -v git >/dev/null 2>&1 || fail "git is required."
if command -v nproc >/dev/null 2>&1; then
  JOBS="$(nproc)"
elif command -v sysctl >/dev/null 2>&1; then
  JOBS="$(sysctl -n hw.ncpu 2>/dev/null || echo 2)"
else
  JOBS=2
fi
JOBS="${ULTRON_BUILD_JOBS:-$JOBS}"

mkdir -p "$SRC_DIR"

need_build_tools() {
  if ! command -v c++ >/dev/null 2>&1 && ! command -v g++ >/dev/null 2>&1 && ! command -v clang++ >/dev/null 2>&1; then
    fail "A C++ compiler is required. On Debian/Ubuntu: sudo apt install build-essential. On macOS: xcode-select --install."
  fi

  CMAKE_BIN="$(command -v cmake || true)"
  if [ -z "$CMAKE_BIN" ]; then
    if [ -x "$ROOT_DIR/.venv/bin/pip" ]; then
      log "cmake not found; installing it into ULTRON's virtual environment (build tool only)..."
      "$ROOT_DIR/.venv/bin/pip" install --quiet "cmake>=3.21"
      CMAKE_BIN="$ROOT_DIR/.venv/bin/cmake"
    else
      fail "cmake is required. On Debian/Ubuntu: sudo apt install cmake. On macOS: brew install cmake."
    fi
  fi
}

fetch() {
  local repo="$1" ref="$2" dir="$3" submodules="${4:-0}"
  if [ -d "$dir/.git" ]; then
    log "Updating $(basename "$dir") to $ref..."
    git -C "$dir" fetch --quiet --depth 1 origin "refs/tags/$ref:refs/tags/$ref" 2>/dev/null \
      || git -C "$dir" fetch --quiet --depth 1 origin "$ref"
    git -C "$dir" -c advice.detachedHead=false checkout --quiet "$ref" 2>/dev/null || git -C "$dir" -c advice.detachedHead=false checkout --quiet FETCH_HEAD
  else
    log "Cloning $(basename "$dir") $ref..."
    git -c advice.detachedHead=false clone --quiet --depth 1 --branch "$ref" "$repo" "$dir"
  fi
  if [ "$submodules" = "1" ]; then
    git -C "$dir" submodule update --quiet --init --recursive --depth 1
  fi
}

build_whisper() {
  need_build_tools
  local dir="$SRC_DIR/whisper.cpp"
  fetch "$WHISPER_REPO" "$WHISPER_REF" "$dir"
  log "Building whisper-cli (CPU, this can take a few minutes)..."
  "$CMAKE_BIN" -S "$dir" -B "$dir/build" -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF \
    -DWHISPER_BUILD_TESTS=OFF -DWHISPER_BUILD_SERVER=OFF -DWHISPER_SDL2=OFF -DWHISPER_CURL=OFF \
    -DGGML_NATIVE=ON > "$dir/build.log" 2>&1 || { tail -n 30 "$dir/build.log" >&2; fail "whisper.cpp configure failed (see $dir/build.log)."; }
  "$CMAKE_BIN" --build "$dir/build" --config Release -j "$JOBS" --target whisper-cli >> "$dir/build.log" 2>&1 \
    || { tail -n 30 "$dir/build.log" >&2; fail "whisper.cpp build failed (see $dir/build.log)."; }
  local bin_dir="$ENGINES_DIR/whisper.cpp"
  rm -rf "$bin_dir" && mkdir -p "$bin_dir"
  install -m 0755 "$dir/build/bin/whisper-cli" "$bin_dir/whisper-cli"
  "$bin_dir/whisper-cli" --help >/dev/null 2>&1 || fail "whisper-cli was built but does not run."
  echo "$WHISPER_REF" > "$ENGINES_DIR/whisper.cpp.version"
  log "whisper-cli installed in $bin_dir"
}

sha256_of() {
  if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | cut -d' ' -f1
  else shasum -a 256 "$1" | cut -d' ' -f1; fi
}

# Install the official prebuilt sd-cli. Returns non-zero to fall back to a build.
install_sd_prebuilt() {
  [ "${ULTRON_SD_FROM_SOURCE:-0}" = "1" ] && return 1
  [ "$SD_REF" = "master-1352-400a530" ] || return 1
  local zip sha
  case "$(uname -s)-$(uname -m)" in
    Linux-x86_64) zip="$SD_LINUX_X64_ZIP"; sha="$SD_LINUX_X64_SHA256" ;;
    Darwin-arm64) zip="$SD_MACOS_ARM64_ZIP"; sha="$SD_MACOS_ARM64_SHA256" ;;
    *) return 1 ;;
  esac
  command -v curl >/dev/null 2>&1 || return 1
  local python_bin
  python_bin="$(command -v python3 || command -v python || true)"
  [ -n "$python_bin" ] || return 1
  local tmp
  tmp="$(mktemp -d)"
  log "Downloading the official stable-diffusion.cpp CPU release ($zip)..."
  if ! curl -fL --progress-bar --retry 3 -o "$tmp/sd.zip" "$SD_RELEASE_URL/$zip"; then
    log "Download failed; building from source instead."
    rm -rf "$tmp"; return 1
  fi
  if [ "$(sha256_of "$tmp/sd.zip")" != "$sha" ]; then
    log "Checksum mismatch for $zip; building from source instead."
    rm -rf "$tmp"; return 1
  fi
  "$python_bin" - "$tmp/sd.zip" "$tmp/x" <<'PY'
import sys, zipfile
with zipfile.ZipFile(sys.argv[1]) as archive:
    archive.extractall(sys.argv[2])
PY
  chmod +x "$tmp/x/sd-cli" 2>/dev/null || true
  if ! "$tmp/x/sd-cli" --help >/dev/null 2>&1; then
    log "The prebuilt sd-cli does not run on this system; building from source instead."
    rm -rf "$tmp"; return 1
  fi
  # sd-cli loads its libraries from its own folder, so they go next to it.
  local bin_dir="$ENGINES_DIR/stable-diffusion.cpp"
  rm -rf "$bin_dir" && mkdir -p "$bin_dir"
  find "$tmp/x" -maxdepth 1 \( -name 'sd-cli' -o -name '*.so*' -o -name '*.dylib' -o -name '*.txt' \) -exec cp -P {} "$bin_dir/" \;
  rm -rf "$tmp"
  "$bin_dir/sd-cli" --help >/dev/null 2>&1 || return 1
  echo "$SD_REF (prebuilt)" > "$ENGINES_DIR/stable-diffusion.cpp.version"
  log "sd-cli installed in $bin_dir"
  return 0
}

build_sd() {
  if install_sd_prebuilt; then return 0; fi
  need_build_tools
  local dir="$SRC_DIR/stable-diffusion.cpp"
  fetch "$SD_REPO" "$SD_REF" "$dir" 1
  log "Building sd-cli (CPU, this can take 10+ minutes on older machines)..."
  "$CMAKE_BIN" -S "$dir" -B "$dir/build" -DCMAKE_BUILD_TYPE=Release -DSD_BUILD_SHARED_LIBS=OFF \
    -DSD_OPENSSL=OFF -DSD_WEBM=OFF -DGGML_NATIVE=ON > "$dir/build.log" 2>&1 \
    || { tail -n 30 "$dir/build.log" >&2; fail "stable-diffusion.cpp configure failed (see $dir/build.log)."; }
  "$CMAKE_BIN" --build "$dir/build" --config Release -j "$JOBS" --target sd-cli >> "$dir/build.log" 2>&1 \
    || { tail -n 30 "$dir/build.log" >&2; fail "stable-diffusion.cpp build failed (see $dir/build.log)."; }
  local bin_dir="$ENGINES_DIR/stable-diffusion.cpp"
  rm -rf "$bin_dir" && mkdir -p "$bin_dir"
  install -m 0755 "$dir/build/bin/sd-cli" "$bin_dir/sd-cli"
  "$bin_dir/sd-cli" --help >/dev/null 2>&1 || fail "sd-cli was built but does not run."
  echo "$SD_REF" > "$ENGINES_DIR/stable-diffusion.cpp.version"
  log "sd-cli installed in $bin_dir"
}

# One engine failing does not stop the other.
STATUS=0
if [ "$TARGET" = "all" ] || [ "$TARGET" = "whisper" ]; then ( build_whisper ) || STATUS=1; fi
if [ "$TARGET" = "all" ] || [ "$TARGET" = "sd" ]; then ( build_sd ) || STATUS=1; fi
[ "$STATUS" = "0" ] || exit 1

log "Done. Restart ULTRON, then install models from Settings."
