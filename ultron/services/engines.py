"""Locate the local inference programs ULTRON runs as child processes.

ULTRON does not link stable-diffusion.cpp into Python. It runs its official
command-line program (``sd-cli``), installed on this machine by
``scripts/install-engines.sh``. The program is looked up in this order:

1. an explicit path in the ``ULTRON_SD_CLI`` environment variable,
2. the engine's own folder inside ULTRON's engine folder
   (``instance/engines/stable-diffusion.cpp`` unless ``ULTRON_ENGINES_DIR``
   points elsewhere),
3. the ``PATH``.
"""

import json
import os
import shutil
import signal
import subprocess
import sys

_engines_dir = None

STABLE_DIFFUSION = {"names": ("sd-cli",), "env": "ULTRON_SD_CLI", "label": "stable-diffusion.cpp",
                    "folder": "stable-diffusion.cpp"}

INSTALL_HINT = "Build it with: ./scripts/install-engines.sh"


def configure(engines_dir):
    global _engines_dir
    _engines_dir = engines_dir


def engines_dir():
    return _engines_dir


def engine_dir(engine):
    """Folder ULTRON's installer puts this engine in, or None."""
    return os.path.join(_engines_dir, engine["folder"]) if _engines_dir else None


def _executable(path):
    return bool(path) and os.path.isfile(path) and os.access(path, os.X_OK)


def find(engine):
    """Absolute path of the engine's program, or None."""
    override = os.environ.get(engine["env"], "").strip()
    if override:
        return override if _executable(override) else None
    exe = ".exe" if sys.platform == "win32" else ""
    for name in engine["names"]:
        folder = engine_dir(engine)
        if folder:
            candidate = os.path.join(folder, name + exe)
            if _executable(candidate):
                return candidate
        found = shutil.which(name)
        if found:
            return found
    return None


BUILD_INFO_FILE = "build-info.json"
GPU_BACKENDS = {"cuda": "CUDA", "vulkan": "Vulkan", "rocm": "ROCm", "metal": "Metal"}


def build_info(binary):
    """What install-engines.sh recorded next to ``binary``, or {} if unknown.

    ``backend`` is "cpu", "cuda", "vulkan", "rocm" or "metal"; ``devices`` is
    the ``sd-cli --list-devices`` output at install time (name, description).
    """
    if not binary:
        return {}
    path = os.path.join(os.path.dirname(binary), BUILD_INFO_FILE)
    try:
        with open(path, encoding="utf-8") as handle:
            info = json.load(handle)
    except (OSError, ValueError):
        return {}
    if not isinstance(info, dict):
        return {}
    backend = str(info.get("backend") or "").lower()
    devices = [d for d in info.get("devices") or [] if isinstance(d, dict) and d.get("name")]
    return {"backend": backend, "devices": devices, "ref": info.get("ref")}


def gpu_devices(info):
    """GPU entries of a build's device list (everything except the CPU)."""
    return [d for d in (info or {}).get("devices", []) if str(d.get("name", "")).upper() != "CPU"]


def missing_message(engine):
    return f"{engine['label']} is not installed ({engine['names'][0]} was not found). {INSTALL_HINT}"


def popen(args, **kwargs):
    """Start a child in its own process group so it can be stopped cleanly."""
    if os.name == "posix":
        kwargs.setdefault("start_new_session", True)
    elif os.name == "nt":  # pragma: no cover - Windows only
        kwargs.setdefault("creationflags", subprocess.CREATE_NEW_PROCESS_GROUP)
    return subprocess.Popen(args, **kwargs)


def stop(proc, grace=3.0):
    """Terminate a child (and its group), escalating to kill if needed."""
    if proc is None or proc.poll() is not None:
        return
    try:
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGTERM)
        else:  # pragma: no cover
            proc.terminate()
    except (OSError, ProcessLookupError):
        try:
            proc.terminate()
        except OSError:
            pass
    try:
        proc.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        try:
            if os.name == "posix":
                os.killpg(proc.pid, signal.SIGKILL)
            else:  # pragma: no cover
                proc.kill()
        except (OSError, ProcessLookupError):
            pass
        try:
            proc.wait(timeout=grace)
        except subprocess.TimeoutExpired:  # pragma: no cover
            pass


def cpu_threads():
    """Threads for CPU inference: physical-ish cores, capped for older PCs."""
    try:
        value = int(os.environ.get("ULTRON_ENGINE_THREADS", "0"))
    except ValueError:
        value = 0
    if value > 0:
        return value
    return max(1, min(4, os.cpu_count() or 4))
