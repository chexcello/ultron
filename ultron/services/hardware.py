"""GPU detection and the "Use GPU" setting shared by the local engines.

Ollama (chat, OCR and vision) picks the GPU by itself. The two engines ULTRON
runs directly follow the ``gpu_acceleration`` setting:

* audio transcription (faster-whisper / CTranslate2) uses an NVIDIA GPU
  through CUDA when one is found, and
* image generation (stable-diffusion.cpp) uses the GPU build that
  ``scripts/install-engines.sh`` installed (CUDA, Vulkan, ROCm or Metal).

Both fall back to the CPU on their own when the GPU cannot be used.
"""

import ctypes
import glob
import os
import shutil
import subprocess
import sys
import threading

GPU_MODES = ("auto", "off")
DEFAULT_GPU_MODE = "auto"

_lock = threading.Lock()
_cache = {}


def normalize_mode(value):
    value = (value or "").strip().lower()
    return value if value in GPU_MODES else DEFAULT_GPU_MODE


def gpu_allowed(settings):
    """True unless the user chose CPU only in Settings."""
    return normalize_mode((settings or {}).get("gpu_acceleration")) != "off"


def _cached(key, compute):
    with _lock:
        if key in _cache:
            return _cache[key]
    value = compute()
    with _lock:
        _cache[key] = value
    return value


def reset_cache():
    with _lock:
        _cache.clear()


def nvidia_gpu_names():
    """Names of NVIDIA GPUs reported by nvidia-smi (empty when none)."""
    def compute():
        binary = shutil.which("nvidia-smi")
        if not binary:
            return []
        try:
            result = subprocess.run([binary, "--query-gpu=name", "--format=csv,noheader"],
                                    capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            return []
        if result.returncode != 0:
            return []
        return [line.strip() for line in result.stdout.splitlines() if line.strip()]
    return _cached("nvidia", compute)


def _cuda_library_dirs():
    """lib folders of the pip-installed NVIDIA CUDA libraries (cuBLAS, cuDNN)."""
    dirs = []
    for base in sys.path:
        dirs.extend(sorted(glob.glob(os.path.join(base, "nvidia", "*", "lib"))))
    return [d for d in dict.fromkeys(dirs) if os.path.isdir(d)]


def preload_cuda_libraries():
    """Load pip-installed cuBLAS/cuDNN so CTranslate2 finds them.

    The libraries only need to be on LD_LIBRARY_PATH, which run.sh sets; this
    covers starting ULTRON another way. Missing libraries are not an error:
    CUDA then fails to load and transcription falls back to the CPU.
    """
    def compute():
        if os.name != "posix" or sys.platform == "darwin":
            return 0
        loaded = 0
        patterns = ("libcublasLt.so.*", "libcublas.so.*", "libcudnn*.so.*")
        for folder in _cuda_library_dirs():
            for pattern in patterns:
                for path in sorted(glob.glob(os.path.join(folder, pattern))):
                    try:
                        ctypes.CDLL(path, mode=ctypes.RTLD_GLOBAL)
                        loaded += 1
                    except OSError:
                        pass
        return loaded
    return _cached("preload", compute)


def cuda_device_count():
    """CUDA devices CTranslate2 (faster-whisper) can see, 0 without CUDA."""
    def compute():
        try:
            import ctranslate2
        except Exception:
            return 0
        try:
            return int(ctranslate2.get_cuda_device_count())
        except Exception:
            return 0
    return _cached("cuda", compute)


def looks_like_gpu_error(error):
    """True for errors from a GPU that could not be used (drivers, libraries, VRAM)."""
    text = str(error).lower()
    return any(word in text for word in (
        "cuda", "cublas", "cudnn", "libcu", "nvrtc", "gpu", "device", "vram",
        "out of memory", "no kernel image",
    ))
