"""Local audio transcription with faster-whisper.

Audio models are not Ollama models, so they live in their own directory
(``AUDIO_MODELS_DIR``, by default ``instance/models/audio/<model id>``) and never mix with the chat, OCR, or
vision models. This module owns three things:

* the catalog of Whisper sizes Ultron offers,
* installing / cancelling / uninstalling them on explicit request, with real
  byte progress read from disk, and
* a single lazily loaded ``WhisperModel`` that unloads after each transcription
  by default, with optional keep-alive for back-to-back use. It runs on an NVIDIA GPU
  (CUDA, FLOAT16) when one is available and allowed in Settings, and on the
  CPU (INT8) otherwise, falling back to the CPU if the GPU cannot be used.
"""

import fnmatch
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

from . import hardware

DEFAULT_AUDIO_MODEL = "base"
DEFAULT_DEVICE = "cpu"
DEFAULT_COMPUTE_TYPE = "int8"
GPU_COMPUTE_TYPE = "float16"

# Model ids are faster-whisper size names, so download_model() resolves them.
AUDIO_MODELS = {
    "tiny": {"label": "Tiny", "repo": "Systran/faster-whisper-tiny", "approx_mb": 75,
             "note": "Fastest, least accurate."},
    "base": {"label": "Base", "repo": "Systran/faster-whisper-base", "approx_mb": 145,
             "note": "Recommended for 8 GB RAM, CPU only."},
    "small": {"label": "Small", "repo": "Systran/faster-whisper-small", "approx_mb": 485,
              "note": "More accurate, noticeably slower on older CPUs."},
    "medium": {"label": "Medium", "repo": "Systran/faster-whisper-medium", "approx_mb": 1530,
               "note": "Slow on CPU; needs several GB of free RAM."},
    "large-v3": {"label": "Large (v3)", "repo": "Systran/faster-whisper-large-v3", "approx_mb": 3090,
                 "note": "Very slow on CPU; best on strong hardware."},
}

# Same file set faster-whisper's download_model() fetches.
MODEL_FILE_PATTERNS = ("config.json", "preprocessor_config.json", "model.bin", "tokenizer.json", "vocabulary.*")
REQUIRED_FILES = ("model.bin", "config.json", "tokenizer.json")
MARKER_FILE = ".ultron-installed.json"
PARTIAL_PREFIX = ".partial-"

AUDIO_EXTENSIONS = (
    ".mp3", ".wav", ".m4a", ".aac", ".ogg", ".oga", ".opus",
    ".flac", ".webm", ".mp4", ".wma", ".aiff", ".aif", ".amr", ".3gp", ".mkv",
)
MAX_AUDIO_BYTES = 512 * 1024 * 1024


class AudioError(Exception):
    """A user-facing audio transcription or model-management failure."""


# ---------------------------------------------------------------------------
# Paths and catalog
# ---------------------------------------------------------------------------

def valid_model_id(model_id):
    return isinstance(model_id, str) and model_id in AUDIO_MODELS


def engine_available():
    """True when the faster-whisper package can be imported."""
    try:
        import faster_whisper  # noqa: F401
    except Exception:
        return False
    return True


ENGINE_MISSING_MESSAGE = (
    "faster-whisper is not installed. Run: .venv/bin/pip install -r requirements.txt"
)


def _model_path(root, model_id):
    return os.path.join(root, model_id)


def _partial_path(root, model_id):
    return os.path.join(root, PARTIAL_PREFIX + model_id)


def _dir_bytes(path):
    """Bytes of model data under ``path``.

    Counts finished files and huggingface_hub's ``*.incomplete`` downloads,
    but not its lock, metadata or tree-cache bookkeeping files.
    """
    total = 0
    for root, _dirs, files in os.walk(path):
        in_cache = os.path.join(".cache", "huggingface") in root
        for name in files:
            if in_cache and not name.endswith(".incomplete"):
                continue
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total


def _read_marker(path):
    try:
        with open(os.path.join(path, MARKER_FILE), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def validate_model_dir(path, expected_sizes=None):
    """Return an error string when ``path`` is not a usable model, else None."""
    if not os.path.isdir(path):
        return "Model folder is missing."
    for name in REQUIRED_FILES:
        file_path = os.path.join(path, name)
        if not os.path.isfile(file_path) or os.path.getsize(file_path) == 0:
            return f"{name} is missing or empty."
    if not any(name.startswith("vocabulary.") for name in os.listdir(path)):
        return "vocabulary file is missing."
    try:
        with open(os.path.join(path, "config.json"), encoding="utf-8") as handle:
            json.load(handle)
    except (OSError, ValueError):
        return "config.json is not valid JSON."
    for name, size in (expected_sizes or {}).items():
        file_path = os.path.join(path, name)
        if not os.path.isfile(file_path):
            return f"{name} is missing."
        if size is not None and os.path.getsize(file_path) != size:
            return f"{name} is incomplete ({os.path.getsize(file_path)} of {size} bytes)."
    return None


def is_installed(root, model_id):
    path = _model_path(root, model_id)
    marker = _read_marker(path)
    if marker is None:
        return False
    return validate_model_dir(path, marker.get("files")) is None


def installed_models(root):
    return [model_id for model_id in AUDIO_MODELS if is_installed(root, model_id)]


def model_statuses(root):
    """Catalog rows with install state for the settings and audio pages."""
    engine = engine_available()
    rows = []
    for model_id, meta in AUDIO_MODELS.items():
        job = downloads.get(model_id)
        installed = is_installed(root, model_id)
        if job and job["status"] == "downloading":
            state = "downloading"
        elif installed:
            state = "installed"
        elif not engine:
            state = "unavailable"
        else:
            state = "not_installed"
        rows.append({
            "id": model_id,
            "label": meta["label"],
            "note": meta["note"],
            "approx_mb": meta["approx_mb"],
            "state": state,
            "installed": installed,
            "loaded": runtime.loaded_model_id == model_id,
            "download": dict(job) if job else None,
        })
    return {"engine_available": engine, "engine_error": None if engine else ENGINE_MISSING_MESSAGE,
            "models": rows}


# ---------------------------------------------------------------------------
# Downloads
# ---------------------------------------------------------------------------

def _expected_files(repo_id):
    """Return {filename: size} for the files download_model() fetches, or None."""
    try:
        from huggingface_hub import HfApi

        info = HfApi().model_info(repo_id, files_metadata=True)
    except Exception:
        return None
    files = {}
    for sibling in info.siblings or []:
        name = sibling.rfilename
        if any(fnmatch.fnmatch(name, pattern) for pattern in MODEL_FILE_PATTERNS):
            files[name] = sibling.size
    return files or None


def _spawn_download(model_id, output_dir):
    """Run faster-whisper's download_model() in a child process.

    A separate process lets the user cancel a download immediately; a thread
    blocked inside an HTTP read cannot be stopped.
    """
    script = (
        "import sys\n"
        "from faster_whisper import download_model\n"
        "download_model(sys.argv[1], output_dir=sys.argv[2])\n"
    )
    # Progress is read from the bytes on disk, so the file must grow as data
    # arrives. Hugging Face's Xet transfer (default in huggingface_hub >= 0.32)
    # buffers chunks in memory and writes 64-256 MB blocks at a time, which
    # makes the bar sit still and then jump (tiny/base go from ~3% to 100%).
    # Plain HTTP streams the file to disk in small pieces, so the bar tracks
    # the real download.
    env = dict(os.environ, HF_HUB_DISABLE_PROGRESS_BARS="1", HF_HUB_DISABLE_XET="1",
               PYTHONWARNINGS="ignore")
    return subprocess.Popen(
        [sys.executable, "-c", script, model_id, output_dir],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        env=env,
    )


def _download_error_text(stderr_text):
    lines = [line.strip() for line in (stderr_text or "").splitlines() if line.strip()]
    last = lines[-1] if lines else ""
    lowered = (stderr_text or "").lower()
    if any(word in lowered for word in ("connectionerror", "name resolution", "max retries", "timed out", "offline")):
        return "Could not reach Hugging Face to download the model. Check your internet connection and try again."
    if "no space left" in lowered:
        return "Not enough disk space to download this model."
    return last[:300] or "The model download failed."


class DownloadManager:
    """At most one audio model download at a time, tracked in memory."""

    POLL_SECONDS = 0.5

    def __init__(self):
        self._lock = threading.Lock()
        self._jobs = {}
        self._procs = {}
        self._cancel = set()

    def get(self, model_id):
        with self._lock:
            job = self._jobs.get(model_id)
            return dict(job) if job else None

    def active(self):
        with self._lock:
            return next((mid for mid, job in self._jobs.items() if job["status"] == "downloading"), None)

    def _update(self, model_id, **fields):
        with self._lock:
            self._jobs.setdefault(model_id, {}).update(fields)

    def start(self, root, model_id):
        if not valid_model_id(model_id):
            raise AudioError("Unknown audio model.")
        if not engine_available():
            raise AudioError(ENGINE_MISSING_MESSAGE)
        if is_installed(root, model_id):
            raise AudioError(f"{AUDIO_MODELS[model_id]['label']} is already installed.")
        with self._lock:
            busy = next((mid for mid, job in self._jobs.items() if job["status"] == "downloading"), None)
            if busy:
                raise AudioError(f"{AUDIO_MODELS[busy]['label']} is already downloading. Wait for it or cancel it first.")
            self._cancel.discard(model_id)
            self._jobs[model_id] = {"status": "downloading", "downloaded": 0, "total": None,
                                    "error": None, "started_at": time.time()}
        thread = threading.Thread(target=self._run, args=(root, model_id), daemon=True)
        thread.start()
        return self.get(model_id)

    def cancel(self, model_id):
        with self._lock:
            job = self._jobs.get(model_id)
            if not job or job["status"] != "downloading":
                return False
            self._cancel.add(model_id)
            proc = self._procs.get(model_id)
        if proc is not None:
            try:
                proc.terminate()
            except OSError:
                pass
        return True

    def _run(self, root, model_id):
        partial = _partial_path(root, model_id)
        final = _model_path(root, model_id)
        try:
            os.makedirs(partial, exist_ok=True)
            expected = _expected_files(AUDIO_MODELS[model_id]["repo"])
            total = sum(size for size in expected.values() if size) if expected else None
            self._update(model_id, total=total or None)
            if model_id in self._cancel:
                raise _Cancelled()

            proc = _spawn_download(model_id, partial)
            with self._lock:
                self._procs[model_id] = proc
            stderr_chunks = []
            reader = threading.Thread(target=lambda: stderr_chunks.append(proc.stderr.read() if proc.stderr else b""),
                                      daemon=True)
            reader.start()
            while proc.poll() is None:
                downloaded = _dir_bytes(partial)
                self._update(model_id, downloaded=min(downloaded, total) if total else downloaded)
                if model_id in self._cancel:
                    proc.terminate()
                time.sleep(self.POLL_SECONDS)
            reader.join(timeout=2)
            if model_id in self._cancel:
                raise _Cancelled()
            if proc.returncode != 0:
                text = b"".join(chunk or b"" for chunk in stderr_chunks).decode("utf-8", "replace")
                raise AudioError(_download_error_text(text))

            problem = validate_model_dir(partial, expected)
            if problem:
                raise AudioError(f"Downloaded model failed verification: {problem} Try installing again.")
            sizes = {name: os.path.getsize(os.path.join(partial, name))
                     for name in os.listdir(partial) if os.path.isfile(os.path.join(partial, name))}
            shutil.rmtree(os.path.join(partial, ".cache"), ignore_errors=True)
            with open(os.path.join(partial, MARKER_FILE), "w", encoding="utf-8") as handle:
                json.dump({"model": model_id, "repo": AUDIO_MODELS[model_id]["repo"],
                           "files": sizes, "installed_at": time.time()}, handle)
            shutil.rmtree(final, ignore_errors=True)
            os.replace(partial, final)
            self._update(model_id, status="installed", downloaded=sum(sizes.values()), error=None)
        except _Cancelled:
            shutil.rmtree(partial, ignore_errors=True)
            self._update(model_id, status="cancelled", error=None)
        except AudioError as error:
            # Keep the partial folder: the next install resumes unfinished files.
            self._update(model_id, status="failed", error=str(error))
        except Exception as error:  # pragma: no cover - defensive
            self._update(model_id, status="failed", error=f"The model download failed: {error}")
        finally:
            with self._lock:
                self._procs.pop(model_id, None)
                self._cancel.discard(model_id)


class _Cancelled(Exception):
    pass


downloads = DownloadManager()


def uninstall(root, model_id):
    if not valid_model_id(model_id):
        raise AudioError("Unknown audio model.")
    if downloads.active() == model_id:
        raise AudioError("This model is still downloading. Cancel the download first.")
    if runtime.busy and runtime.loaded_model_id == model_id:
        raise AudioError("This model is transcribing right now. Try again when it finishes.")
    runtime.unload(model_id)
    path = _model_path(root, model_id)
    existed = os.path.isdir(path) or os.path.isdir(_partial_path(root, model_id))
    shutil.rmtree(path, ignore_errors=True)
    shutil.rmtree(_partial_path(root, model_id), ignore_errors=True)
    return existed


# ---------------------------------------------------------------------------
# Model lifecycle and transcription
# ---------------------------------------------------------------------------

def _keep_alive_seconds(model_id=None):
    default = 60.0 if model_id in ("tiny", "base") else 0.0
    try:
        return max(0.0, float(os.environ.get("ULTRON_AUDIO_KEEP_ALIVE", str(default))))
    except ValueError:
        return 0.0


class WhisperRuntime:
    """Holds at most one loaded WhisperModel and unloads it when idle."""

    def __init__(self):
        self._lock = threading.Lock()        # guards the fields below
        self._work = threading.Lock()        # one transcription at a time
        self._model = None
        self.loaded_model_id = None
        self._timer = None
        self.busy = False
        self.device = None          # "cuda" or "cpu" for the loaded model
        self.gpu_error = None       # why the GPU was last skipped, if it failed

    def _cancel_timer(self):
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def unload(self, model_id=None):
        """Drop the loaded model (only if it is ``model_id`` when given)."""
        with self._lock:
            if model_id is not None and self.loaded_model_id != model_id:
                return False
            self._cancel_timer()
            had_model = self._model is not None
            self._model = None
            self.loaded_model_id = None
            self.device = None
        if had_model:
            import gc

            gc.collect()
        return had_model

    def _schedule_unload(self):
        seconds = _keep_alive_seconds(self.loaded_model_id)
        with self._lock:
            self._cancel_timer()
            if seconds <= 0:
                timer = None
            else:
                timer = threading.Timer(seconds, self._idle_unload)
                timer.daemon = True
                self._timer = timer
        if timer is None:
            self.unload()
        else:
            timer.start()

    def _idle_unload(self):
        if self._work.acquire(blocking=False):
            try:
                self.unload()
            finally:
                self._work.release()

    def plan_device(self, use_gpu=True):
        """("cuda" | "cpu", compute type) for the next model load.

        ULTRON_AUDIO_DEVICE / ULTRON_AUDIO_COMPUTE_TYPE still override this.
        """
        forced = os.environ.get("ULTRON_AUDIO_DEVICE", "").strip()
        compute = os.environ.get("ULTRON_AUDIO_COMPUTE_TYPE", "").strip()
        if forced:
            device = forced
        elif use_gpu and self.gpu_error is None and hardware.cuda_device_count() > 0:
            device = "cuda"
        else:
            device = DEFAULT_DEVICE
        if not compute:
            compute = GPU_COMPUTE_TYPE if device == "cuda" else DEFAULT_COMPUTE_TYPE
        return device, compute

    def _load(self, root, model_id, use_gpu=True):
        device, compute_type = self.plan_device(use_gpu)
        with self._lock:
            self._cancel_timer()
            if self._model is not None and self.loaded_model_id == model_id and self.device == device:
                return self._model
        # Never hold two Whisper models: drop the old one before loading.
        self.unload()
        try:
            from faster_whisper import WhisperModel
        except Exception as error:
            raise AudioError(ENGINE_MISSING_MESSAGE) from error
        threads = min(4, os.cpu_count() or 4)
        if device == "cuda":
            hardware.preload_cuda_libraries()
        try:
            model = WhisperModel(_model_path(root, model_id), device=device,
                                 compute_type=compute_type, cpu_threads=threads)
        except MemoryError as error:
            raise AudioError("Not enough memory to load this audio model. Try a smaller model or close other apps.") from error
        except Exception as error:
            if device == "cuda" and not os.environ.get("ULTRON_AUDIO_DEVICE"):
                # The GPU could not be used (drivers, CUDA libraries, VRAM): use the CPU.
                self.gpu_error = str(error) or type(error).__name__
                return self._load(root, model_id, use_gpu=False)
            raise AudioError(f"Could not load the {AUDIO_MODELS[model_id]['label']} audio model: {error}") from error
        with self._lock:
            self._model = model
            self.loaded_model_id = model_id
            self.device = device
        return model

    def transcribe(self, root, model_id, audio_path, before_load=None, use_gpu=True):
        """Yield ("info", {...}) once, then ("segment", {...}) per segment."""
        check_ready(root, model_id)
        if not self._work.acquire(blocking=False):
            raise AudioError("Another transcription is already running. Wait for it to finish.")
        self.busy = True
        try:
            if before_load is not None:
                before_load()
            model = self._load(root, model_id, use_gpu)
            emitted = False      # a segment was sent
            info_sent = False
            while True:
                try:
                    # task="transcribe" keeps the spoken language (no translation).
                    segments, info = model.transcribe(audio_path, task="transcribe", vad_filter=True, beam_size=5)
                    if not info_sent:
                        info_sent = True
                        yield "info", {
                            "language": getattr(info, "language", None),
                            "language_probability": getattr(info, "language_probability", None),
                            "duration": getattr(info, "duration", None),
                            "device": self.device,
                        }
                    for segment in segments:
                        text = (segment.text or "").strip()
                        if text:
                            emitted = True
                            yield "segment", {"start": segment.start, "end": segment.end, "text": text}
                    break
                except AudioError:
                    raise
                except Exception as error:
                    # CUDA libraries load lazily, so a broken GPU setup can
                    # first fail here. Retry once on the CPU if nothing was
                    # transcribed yet.
                    if (self.device == "cuda" and not emitted and not os.environ.get("ULTRON_AUDIO_DEVICE")
                            and hardware.looks_like_gpu_error(error)):
                        self.gpu_error = str(error) or type(error).__name__
                        self.unload()
                        model = self._load(root, model_id, use_gpu=False)
                        continue
                    if emitted:
                        raise AudioError(f"Transcription stopped partway through: {error}") from error
                    raise AudioError(_decode_error_text(error)) from error
        finally:
            self.busy = False
            self._work.release()
            self._schedule_unload()

    def device_status(self, use_gpu=True):
        """How transcription will run, for Settings and the Audio tab."""
        names = hardware.nvidia_gpu_names()
        device, compute = self.plan_device(use_gpu)
        if device == "cuda":
            label = f"GPU · {names[0]}" if names else "GPU · CUDA"
        else:
            label = "CPU"
        if not use_gpu:
            detail = "CPU only (GPU turned off in Settings)."
        elif device == "cuda":
            detail = f"NVIDIA GPU with CUDA ({compute.upper()})" + (f": {names[0]}." if names else ".")
        elif self.gpu_error:
            detail = "CPU (INT8). The GPU could not be used: " + self.gpu_error[:200]
        elif names:
            detail = ("CPU (INT8). NVIDIA GPU detected, but CUDA libraries (cuBLAS/cuDNN) are not "
                      "installed for faster-whisper.")
        else:
            detail = "CPU (INT8). faster-whisper only supports NVIDIA CUDA for GPU acceleration."
        return {"device": device, "compute_type": compute, "label": label, "detail": detail,
                "gpu": device == "cuda"}


def check_ready(root, model_id):
    """Raise AudioError when ``model_id`` cannot transcribe right now."""
    if not valid_model_id(model_id):
        raise AudioError("Unknown audio model.")
    if not engine_available():
        raise AudioError(ENGINE_MISSING_MESSAGE)
    if not is_installed(root, model_id):
        raise AudioError(f"The {AUDIO_MODELS[model_id]['label']} audio model is not installed. "
                         "Install it in Settings → Audio transcription.")
    if runtime.busy:
        raise AudioError("Another transcription is already running. Wait for it to finish.")


def _decode_error_text(error):
    name = type(error).__name__
    module = type(error).__module__ or ""
    text = str(error)
    if module.startswith("av") or "InvalidData" in name or "invalid data" in text.lower() or "decod" in text.lower():
        return "This file could not be read as audio. It may be damaged or use an unsupported format."
    return f"Could not process this audio file: {text or name}"


runtime = WhisperRuntime()


def save_upload_to_temp(uploaded):
    """Write an uploaded audio file to a temporary path and return the path."""
    filename = (uploaded.filename or "").lower()
    ext = os.path.splitext(filename)[1]
    if ext not in AUDIO_EXTENSIONS:
        raise AudioError("Unsupported audio type. Use MP3, WAV, M4A, OGG, OPUS, FLAC, WebM, or another common format.")
    handle = tempfile.NamedTemporaryFile(prefix="ultron-audio-", suffix=ext, delete=False)
    try:
        with handle:
            shutil.copyfileobj(uploaded.stream, handle, length=1024 * 1024)
        size = os.path.getsize(handle.name)
    except Exception:
        os.unlink(handle.name)
        raise
    if size == 0:
        os.unlink(handle.name)
        raise AudioError("The selected audio file is empty.")
    return handle.name


def unload_ollama_specialists(base_url, models):
    """Ask Ollama to release separate OCR/vision models before Whisper loads (best effort)."""
    from urllib import request as urlrequest

    from . import ollama

    try:
        req = urlrequest.Request(f"{ollama.normalize_base_url(base_url)}/api/ps", method="GET")
        with urlrequest.urlopen(req, timeout=1.5) as response:
            running = {item.get("name") or item.get("model") for item in json.load(response).get("models", [])}
    except Exception:
        return []
    released = []
    for name in models:
        if not name:
            continue
        match = next((r for r in running if r and (r == name or r.split(":")[0] == name.split(":")[0])), None)
        if not match:
            continue
        try:
            body = json.dumps({"model": match, "keep_alive": 0}).encode("utf-8")
            req = urlrequest.Request(f"{ollama.normalize_base_url(base_url)}/api/generate", data=body,
                                     headers={"Content-Type": "application/json"}, method="POST")
            with urlrequest.urlopen(req, timeout=5) as response:
                response.read()
            released.append(match)
        except Exception:
            pass
    return released
