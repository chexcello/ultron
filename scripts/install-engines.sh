#!/usr/bin/env bash
# Install ULTRON's local image generation engine from its official source:
#
#   stable-diffusion.cpp  https://github.com/leejet/stable-diffusion.cpp -> sd-cli
#
# On Linux x86_64 and Apple Silicon Macs an official prebuilt release is used,
# checked against its SHA-256. The script picks the build for this computer's
# graphics card so images are made on the GPU:
#
#   NVIDIA GPU (nvidia-smi works)   -> CUDA 12 build (~1.1 GB download)
#   AMD GPU with ROCm installed     -> ROCm build
#   any GPU with a Vulkan driver    -> Vulkan build (~40 MB)
#   Apple Silicon                   -> Metal (the macOS build)
#   no usable GPU                   -> CPU build
#
# Each GPU build is tried in that order and kept only if it runs and sees a
# GPU (sd-cli --list-devices); otherwise the next one is tried, ending with
# the CPU build. Set ULTRON_SD_BACKEND=cpu|cuda|vulkan|rocm to choose one.
# Elsewhere, or when no prebuilt program runs (for example an older Linux),
# it is built from source with CUDA, Vulkan or Metal when their SDKs are
# present, which can take a long time. Set ULTRON_SD_FROM_SOURCE=1 to always
# build.
#
# The program goes into instance/engines/stable-diffusion.cpp, where ULTRON
# looks for it, with a build-info.json saying which backend it uses. No
# models are downloaded here: install models from Settings. Rerun this script
# after installing a GPU or its drivers to switch to a GPU build.
#
# Usage: scripts/install-engines.sh
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
ENGINES_DIR="${ULTRON_ENGINES_DIR:-$ROOT_DIR/instance/engines}"
SRC_DIR="$ENGINES_DIR/src"

# Pinned, tested versions. Override to try another release.
SD_REPO="https://github.com/leejet/stable-diffusion.cpp.git"
SD_REF="${ULTRON_SD_REF:-master-1352-400a530}"
SD_RELEASE_URL="https://github.com/leejet/stable-diffusion.cpp/releases/download/master-1352-400a530"
SD_LINUX_X64_ZIP="sd-master-400a530-bin-Linux-Ubuntu-24.04-x86_64.zip"
SD_LINUX_X64_SHA256="d4ea6a1a1e3d98ae55efb136ea62c1e86406547896766fc14dd75cc75e9393dd"
SD_MACOS_ARM64_ZIP="sd-master-400a530-bin-Darwin-macOS-26.7.3-arm64.zip"
SD_MACOS_ARM64_SHA256="102e391f5a3cebfba1c31aa78d00bf3f26a6f5fcb013e5100797234af396a904"
SD_LINUX_X64_CUDA_ZIP="sd-master-400a530-bin-Linux-Ubuntu-24.04-x86_64-cuda12.zip"
SD_LINUX_X64_CUDA_SHA256="371de58a09cde25469771796e8d7fdd49d81d902bd8c722ec7bf110aa2abb4ef"
SD_LINUX_X64_VULKAN_ZIP="sd-master-400a530-bin-Linux-Ubuntu-24.04-x86_64-vulkan.zip"
SD_LINUX_X64_VULKAN_SHA256="62a5d3f3913ec80cda499c2d2bd52e6d2e49eff6aa021dfbb2a5aa2bb8193d61"
SD_LINUX_X64_ROCM_ZIP="sd-master-400a530-bin-Linux-Ubuntu-24.04-x86_64-rocm-10.1.0.zip"
SD_LINUX_X64_ROCM_SHA256="ad89be621224bf44ea556ea6d3601eb7bb8592992cd6c6e19e79f59440e47b2d"
SD_BACKEND="${ULTRON_SD_BACKEND:-auto}"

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

sha256_of() {
  if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | cut -d' ' -f1
  else shasum -a 256 "$1" | cut -d' ' -f1; fi
}

PYTHON_BIN="$(command -v python3 || command -v python || true)"
BIN_DIR="$ENGINES_DIR/stable-diffusion.cpp"

# GPU builds worth trying on this machine, best first, then "cpu".
backend_candidates() {
  case "$SD_BACKEND" in
    cpu|cuda|vulkan|rocm) echo "$SD_BACKEND"; [ "$SD_BACKEND" = "cpu" ] || echo cpu; return ;;
  esac
  if command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi -L >/dev/null 2>&1; then
    echo cuda
  fi
  if [ -d /opt/rocm ] || command -v rocminfo >/dev/null 2>&1; then
    echo rocm
  fi
  if has_vulkan_loader; then
    echo vulkan
  fi
  echo cpu
}

has_vulkan_loader() {
  if command -v ldconfig >/dev/null 2>&1 && ldconfig -p 2>/dev/null | grep -q 'libvulkan\.so\.1'; then return 0; fi
  local dir
  for dir in /usr/lib /usr/lib64 /usr/lib/x86_64-linux-gnu /usr/local/lib; do
    [ -e "$dir/libvulkan.so.1" ] && return 0
  done
  return 1
}

# Print "name<TAB>description" for each device sd-cli can use.
list_devices() {
  "$1" --list-devices 2>/dev/null | awk -F'\t' 'NF >= 2 && $1 != "" && $1 !~ / /' || true
}

has_gpu_device() {
  list_devices "$1" | cut -f1 | grep -viqx 'cpu'
}

# Record which backend the installed sd-cli uses, for ULTRON's Settings page.
write_build_info() {
  local backend="$1" source="$2"
  [ -n "$PYTHON_BIN" ] || return 0
  list_devices "$BIN_DIR/sd-cli" | "$PYTHON_BIN" -c '
import json, sys
backend, source, ref, path = sys.argv[1:5]
devices = []
for line in sys.stdin:
    name, _, description = line.rstrip("\n").partition("\t")
    if name:
        devices.append({"name": name, "description": description.strip()})
with open(path, "w", encoding="utf-8") as handle:
    json.dump({"backend": backend, "source": source, "ref": ref, "devices": devices}, handle, indent=2)
' "$backend" "$source" "$SD_REF" "$BIN_DIR/build-info.json"
}

# Download, verify and test one prebuilt zip. Installs it and returns 0 if
# it runs (and, for a GPU build, sees a GPU).
try_prebuilt() {
  local backend="$1" zip="$2" sha="$3" label="$4"
  local tmp
  tmp="$(mktemp -d)"
  log "Downloading the official stable-diffusion.cpp $label release ($zip)..."
  if ! curl -fL --progress-bar --retry 3 -o "$tmp/sd.zip" "$SD_RELEASE_URL/$zip"; then
    log "Download failed."
    rm -rf "$tmp"; return 1
  fi
  if [ "$(sha256_of "$tmp/sd.zip")" != "$sha" ]; then
    log "Checksum mismatch for $zip."
    rm -rf "$tmp"; return 1
  fi
  # Extract keeping the archive's symlinks (the CUDA build uses them for its
  # libraries) and flatten folders such as build/bin into one directory.
  if ! "$PYTHON_BIN" - "$tmp/sd.zip" "$tmp/x" <<'PY'
import os, stat, sys, zipfile
src, dest = sys.argv[1], sys.argv[2]
os.makedirs(dest, exist_ok=True)
with zipfile.ZipFile(src) as archive:
    for info in archive.infolist():
        if info.is_dir():
            continue
        name = os.path.basename(info.filename)
        if not name or name in (".", ".."):
            continue
        target = os.path.join(dest, name)
        mode = info.external_attr >> 16
        data = archive.read(info)
        if stat.S_ISLNK(mode):
            if os.path.lexists(target):
                os.unlink(target)
            os.symlink(data.decode("utf-8"), target)
        else:
            with open(target, "wb") as handle:
                handle.write(data)
            if mode & 0o111 or name.startswith("sd-"):
                os.chmod(target, 0o755)
PY
  then
    log "Could not unpack $zip."
    rm -rf "$tmp"; return 1
  fi
  if ! "$tmp/x/sd-cli" --help >/dev/null 2>&1; then
    log "The $label build does not run on this system (missing drivers or libraries)."
    rm -rf "$tmp"; return 1
  fi
  if [ "$backend" != "cpu" ] && ! has_gpu_device "$tmp/x/sd-cli"; then
    log "The $label build runs, but found no GPU it can use."
    rm -rf "$tmp"; return 1
  fi
  # sd-cli loads its libraries from its own folder, so they go next to it.
  rm -rf "$BIN_DIR" && mkdir -p "$BIN_DIR"
  find "$tmp/x" -maxdepth 1 \( -name 'sd-cli' -o -name '*.so*' -o -name '*.dylib' -o -name '*.txt' \) -exec cp -P {} "$BIN_DIR/" \;
  rm -rf "$tmp"
  "$BIN_DIR/sd-cli" --help >/dev/null 2>&1 || return 1
  write_build_info "$backend" prebuilt
  echo "$SD_REF (prebuilt, $backend)" > "$ENGINES_DIR/stable-diffusion.cpp.version"
  if [ "$backend" = "cpu" ]; then
    log "sd-cli (CPU) installed in $BIN_DIR"
  else
    log "sd-cli ($label) installed in $BIN_DIR. GPU: $(list_devices "$BIN_DIR/sd-cli" | grep -vi '^cpu' | head -n1 | cut -f2)"
  fi
  return 0
}

# Install the official prebuilt sd-cli. Returns non-zero to fall back to a build.
install_sd_prebuilt() {
  [ "${ULTRON_SD_FROM_SOURCE:-0}" = "1" ] && return 1
  [ "$SD_REF" = "master-1352-400a530" ] || return 1
  command -v curl >/dev/null 2>&1 || return 1
  [ -n "$PYTHON_BIN" ] || return 1
  case "$(uname -s)-$(uname -m)" in
    Darwin-arm64)
      # The macOS build includes Metal, so it uses the Apple GPU.
      try_prebuilt metal "$SD_MACOS_ARM64_ZIP" "$SD_MACOS_ARM64_SHA256" "Metal (Apple GPU)"
      return ;;
    Linux-x86_64) ;;
    *) return 1 ;;
  esac
  local backend
  for backend in $(backend_candidates); do
    case "$backend" in
      cuda) try_prebuilt cuda "$SD_LINUX_X64_CUDA_ZIP" "$SD_LINUX_X64_CUDA_SHA256" "CUDA (NVIDIA GPU)" && return 0 ;;
      rocm) try_prebuilt rocm "$SD_LINUX_X64_ROCM_ZIP" "$SD_LINUX_X64_ROCM_SHA256" "ROCm (AMD GPU)" && return 0 ;;
      vulkan) try_prebuilt vulkan "$SD_LINUX_X64_VULKAN_ZIP" "$SD_LINUX_X64_VULKAN_SHA256" "Vulkan (GPU)" && return 0 ;;
      cpu) try_prebuilt cpu "$SD_LINUX_X64_ZIP" "$SD_LINUX_X64_SHA256" "CPU" && return 0 ;;
    esac
  done
  log "No prebuilt program runs here; building from source instead."
  return 1
}

# GPU option for a source build, from the SDKs found on this machine.
source_backend() {
  if [ "$(uname -s)" = "Darwin" ]; then echo metal; return; fi
  case "$SD_BACKEND" in cpu) echo cpu; return ;; esac
  if { [ "$SD_BACKEND" = "auto" ] || [ "$SD_BACKEND" = "cuda" ]; } && command -v nvcc >/dev/null 2>&1; then
    echo cuda; return
  fi
  if { [ "$SD_BACKEND" = "auto" ] || [ "$SD_BACKEND" = "vulkan" ]; } && command -v glslc >/dev/null 2>&1 && has_vulkan_loader; then
    echo vulkan; return
  fi
  echo cpu
}

configure_sd() {
  local dir="$1" backend="$2" flags=()
  case "$backend" in
    cuda) flags+=(-DSD_CUDA=ON) ;;
    vulkan) flags+=(-DSD_VULKAN=ON) ;;
    metal) flags+=(-DSD_METAL=ON) ;;
  esac
  rm -rf "$dir/build"
  "$CMAKE_BIN" -S "$dir" -B "$dir/build" -DCMAKE_BUILD_TYPE=Release -DSD_BUILD_SHARED_LIBS=OFF \
    -DSD_OPENSSL=OFF -DSD_WEBM=OFF -DGGML_NATIVE=ON ${flags[@]+"${flags[@]}"} > "$dir/build.log" 2>&1
}

build_sd() {
  if install_sd_prebuilt; then return 0; fi
  need_build_tools
  local dir="$SRC_DIR/stable-diffusion.cpp"
  fetch "$SD_REPO" "$SD_REF" "$dir" 1
  local backend
  backend="$(source_backend)"
  if ! configure_sd "$dir" "$backend"; then
    if [ "$backend" != "cpu" ]; then
      log "Configuring with $backend failed; building for the CPU instead."
      backend=cpu
      configure_sd "$dir" cpu \
        || { tail -n 30 "$dir/build.log" >&2; fail "stable-diffusion.cpp configure failed (see $dir/build.log)."; }
    else
      tail -n 30 "$dir/build.log" >&2; fail "stable-diffusion.cpp configure failed (see $dir/build.log)."
    fi
  fi
  log "Building sd-cli ($backend, this can take 10+ minutes on older machines)..."
  "$CMAKE_BIN" --build "$dir/build" --config Release -j "$JOBS" --target sd-cli >> "$dir/build.log" 2>&1 \
    || { tail -n 30 "$dir/build.log" >&2; fail "stable-diffusion.cpp build failed (see $dir/build.log)."; }
  rm -rf "$BIN_DIR" && mkdir -p "$BIN_DIR"
  install -m 0755 "$dir/build/bin/sd-cli" "$BIN_DIR/sd-cli"
  "$BIN_DIR/sd-cli" --help >/dev/null 2>&1 || fail "sd-cli was built but does not run."
  if [ "$backend" != "cpu" ] && ! has_gpu_device "$BIN_DIR/sd-cli"; then
    log "sd-cli was built with $backend but found no GPU; it will run on the CPU."
  fi
  write_build_info "$backend" source
  echo "$SD_REF ($backend)" > "$ENGINES_DIR/stable-diffusion.cpp.version"
  log "sd-cli installed in $BIN_DIR"
}

build_sd

log "Done. Restart ULTRON, then install models from Settings."
