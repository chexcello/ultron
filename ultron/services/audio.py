"""Local audio transcription with whisper.cpp.

Audio models are not Ollama models. They are whisper.cpp GGML files stored in
their own directory (``AUDIO_MODELS_DIR``, by default
``instance/models/audio``) and never mix with the chat, OCR, vision, or image
models. This module owns:

* the catalog of GGML Whisper models Ultron offers (from the official
  ``ggerganov/whisper.cpp`` Hugging Face repository),
* installing / cancelling / uninstalling them on explicit request through the
  shared :mod:`model_store`, and
* running ``whisper-cli`` for one transcription at a time, streaming its
  segments, progress and detected language, and stopping it on cancel.

whisper-cli loads the model when it starts and frees all of its memory when it
exits, so no model stays resident between transcriptions.
"""

import os
import re
import shutil
import subprocess
import tempfile
import threading
import queue
import wave

from . import engines
from .model_store import ModelError, ModelStore

WHISPER_REPO = "ggerganov/whisper.cpp"
DEFAULT_AUDIO_MODEL = "base-q5_1"


class AudioError(ModelError):
    """A user-facing audio transcription or model-management failure."""


def _model(label, file, size, sha256, note):
    return {"label": label, "repo": WHISPER_REPO, "file": file, "size": size, "sha256": sha256, "note": note}


# Multilingual models only: speech stays in its original language.
# Sizes and SHA-256 come from the Hugging Face repository listing.
AUDIO_MODELS = {
    "tiny-q5_1": _model("Tiny (Q5_1)", "ggml-tiny-q5_1.bin", 32152673,
                        "818710568da3ca15689e31a743197b520007872ff9576237bda97bd1b469c3d7",
                        "Smallest and fastest. For very old or 4 GB RAM PCs."),
    "tiny": _model("Tiny", "ggml-tiny.bin", 77691713,
                   "be07e048e1e599ad46341c8d2a135645097a538221678b7acdd1b1919c6e1b21",
                   "Fast, least accurate."),
    "base-q5_1": _model("Base (Q5_1)", "ggml-base-q5_1.bin", 59707625,
                        "422f1ae452ade6f30a004d7e5c6a43195e4433bc370bf23fac9cc591f01a8898",
                        "Recommended for low-end PCs and 8 GB RAM, CPU only."),
    "base": _model("Base", "ggml-base.bin", 147951465,
                   "60ed5bc3dd14eea856493d334349b405782ddcaf0028d4b5df4088345fba2efe",
                   "Unquantized Base. Slightly more RAM than Base (Q5_1)."),
    "small-q5_1": _model("Small (Q5_1)", "ggml-small-q5_1.bin", 190085487,
                         "ae85e4a935d7a567bd102fe55afc16bb595bdb618e11b2fc7591bc08120411bb",
                         "More accurate, noticeably slower on older CPUs."),
    "small": _model("Small", "ggml-small.bin", 487601967,
                    "1be3a9b2063867b937e64e2ec7483364a79917e157fa98c5d94b5c1fffea987b",
                    "Unquantized Small. Needs about 1 GB of free RAM."),
    "medium-q5_0": _model("Medium (Q5_0)", "ggml-medium-q5_0.bin", 539212467,
                          "19fea4b380c3a618ec4723c3eef2eb785ffba0d0538cf43f8f235e7b3b34220f",
                          "Slow on CPU; needs about 2 GB of free RAM."),
    "large-v3-turbo-q5_0": _model("Large v3 Turbo (Q5_0)", "ggml-large-v3-turbo-q5_0.bin", 574041195,
                                  "394221709cd5ad1f40c46e6031ca61bce88931e6e088c188294c6d5a55ffa7e2",
                                  "Most accurate here. Slow on CPU; best on strong hardware."),
}

AUDIO_EXTENSIONS = (
    ".mp3", ".wav", ".m4a", ".aac", ".ogg", ".oga", ".opus",
    ".flac", ".webm", ".mp4", ".wma", ".aiff", ".aif", ".amr", ".3gp", ".mkv",
)
# whisper.cpp reads these itself (miniaudio + stb_vorbis); everything else
# goes through FFmpeg first.
NATIVE_EXTENSIONS = (".wav", ".mp3", ".flac", ".ogg")
MAX_AUDIO_BYTES = 512 * 1024 * 1024

downloads = ModelStore(AUDIO_MODELS, error_cls=AudioError, kind="audio model")


# ---------------------------------------------------------------------------
# Catalog and engine
# ---------------------------------------------------------------------------

def valid_model_id(model_id):
    return downloads.valid(model_id)


def engine_path():
    return engines.find(engines.WHISPER)


def engine_available():
    """True when the whisper-cli program can be found."""
    return engine_path() is not None


ENGINE_MISSING_MESSAGE = engines.missing_message(engines.WHISPER)


def ffmpeg_path():
    override = os.environ.get("ULTRON_FFMPEG", "").strip()
    if override:
        return override if os.path.isfile(override) else None
    return shutil.which("ffmpeg")


def model_path(root, model_id):
    return downloads.path(root, model_id)


def is_installed(root, model_id):
    return downloads.is_installed(root, model_id)


def installed_models(root):
    return downloads.installed(root)


def model_statuses(root):
    """Catalog rows with install state for the settings and audio pages."""
    engine = engine_available()
    return {
        "engine": "whisper.cpp",
        "engine_available": engine,
        "engine_error": None if engine else ENGINE_MISSING_MESSAGE,
        "ffmpeg_available": ffmpeg_path() is not None,
        # Downloads do not need the engine, so models stay installable.
        "models": downloads.rows(root, True, runtime.loaded_model_id),
    }


def uninstall(root, model_id):
    if not valid_model_id(model_id):
        raise AudioError("Unknown audio model.")
    if runtime.busy and runtime.loaded_model_id == model_id:
        raise AudioError("This model is transcribing right now. Try again when it finishes.")
    return downloads.uninstall(root, model_id)


# ---------------------------------------------------------------------------
# Transcription
# ---------------------------------------------------------------------------

_SEGMENT_RE = re.compile(
    r"^\[(\d+):(\d{2}):(\d{2})[.,](\d{3}) --> (\d+):(\d{2}):(\d{2})[.,](\d{3})\]\s?(.*)$"
)
_LANGUAGE_RE = re.compile(r"auto-detected language:\s*([a-z]{2,3})\s*\(p\s*=\s*([0-9.]+)\)")
_PROGRESS_RE = re.compile(r"progress\s*=\s*(\d+)%")


def _seconds(h, m, s, ms):
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000.0


def parse_segment(line):
    """Parse one whisper-cli stdout line, or return None."""
    match = _SEGMENT_RE.match(line.strip("\r\n"))
    if not match:
        return None
    groups = match.groups()
    text = groups[8].strip()
    return {"start": _seconds(*groups[0:4]), "end": _seconds(*groups[4:8]), "text": text}


def parse_language(line):
    match = _LANGUAGE_RE.search(line)
    if not match:
        return None
    return match.group(1), float(match.group(2))


def parse_progress(line):
    match = _PROGRESS_RE.search(line)
    return int(match.group(1)) if match else None


def wav_duration(path):
    try:
        with wave.open(path, "rb") as handle:
            frames, rate = handle.getnframes(), handle.getframerate()
    except (wave.Error, OSError, EOFError):
        return None
    return frames / float(rate) if rate else None


class _Cancelled(Exception):
    pass


class WhisperRuntime:
    """Runs one whisper-cli transcription at a time and can stop it."""

    def __init__(self):
        self._lock = threading.Lock()
        self._work = threading.Lock()
        self._proc = None
        self._cancel = threading.Event()
        self.loaded_model_id = None
        self.busy = False

    # Kept for callers that used the old in-process runtime.
    def unload(self, model_id=None):
        return False

    def _set_proc(self, proc):
        with self._lock:
            self._proc = proc
        if proc is not None and self._cancel.is_set():
            engines.stop(proc)

    def cancel(self):
        """Stop the running transcription. Returns False when idle."""
        with self._lock:
            if not self.busy:
                return False
            self._cancel.set()
            proc = self._proc
        engines.stop(proc)
        return True

    def _convert(self, source, workdir):
        """Return a path whisper-cli can read, converting with FFmpeg when needed."""
        ext = os.path.splitext(source)[1].lower()
        ffmpeg = ffmpeg_path()
        if not ffmpeg:
            if ext in NATIVE_EXTENSIONS:
                return source
            raise AudioError(
                f"FFmpeg is needed to read {ext.lstrip('.').upper() or 'this'} files. Install FFmpeg, "
                "or convert the recording to WAV, MP3, FLAC, or OGG Vorbis."
            )
        target = os.path.join(workdir, "audio-16k.wav")
        proc = engines.popen(
            [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", source,
             "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "-f", "wav", target],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        )
        self._set_proc(proc)
        try:
            _out, err = proc.communicate()
        finally:
            self._set_proc(None)
        if self._cancel.is_set():
            raise _Cancelled()
        if proc.returncode != 0 or not os.path.isfile(target) or os.path.getsize(target) <= 44:
            raise AudioError("This file could not be read as audio. It may be damaged or use an unsupported format.")
        return target

    def _command(self, binary, model_file, audio_file):
        args = [binary, "-m", model_file, "-f", audio_file,
                # auto-detect and keep the spoken language (no translation)
                "-l", "auto", "-t", str(engines.cpu_threads()), "-pp"]
        if os.environ.get("ULTRON_AUDIO_GPU", "0") != "1":
            args.append("-ng")
        return args

    def transcribe(self, root, model_id, audio_path, before_load=None):
        """Yield ("info", {...}), ("progress", {...}) and ("segment", {...}) events."""
        check_ready(root, model_id)
        if not self._work.acquire(blocking=False):
            raise AudioError("Another transcription is already running. Wait for it to finish.")
        workdir = tempfile.mkdtemp(prefix="ultron-audio-work-")
        with self._lock:
            self.busy = True
            self.loaded_model_id = model_id
            self._cancel.clear()
        proc = None
        try:
            binary = engine_path()
            if not binary:
                raise AudioError(ENGINE_MISSING_MESSAGE)
            if before_load is not None:
                before_load()
            wav = self._convert(audio_path, workdir)
            duration = wav_duration(wav)
            yield "info", {"language": None, "language_probability": None, "duration": duration}

            proc = engines.popen(self._command(binary, model_path(root, model_id), wav),
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
            self._set_proc(proc)
            events = queue.Queue()
            stderr_tail = []

            def read_stdout():
                for raw in iter(proc.stdout.readline, b""):
                    segment = parse_segment(raw.decode("utf-8", "replace"))
                    if segment and segment["text"]:
                        events.put(("segment", segment))
                events.put(("eof", "stdout"))

            def read_stderr():
                for raw in iter(proc.stderr.readline, b""):
                    line = raw.decode("utf-8", "replace").strip()
                    if not line:
                        continue
                    stderr_tail.append(line)
                    del stderr_tail[:-40]
                    language = parse_language(line)
                    if language:
                        events.put(("language", language))
                        continue
                    percent = parse_progress(line)
                    if percent is not None:
                        events.put(("progress", percent))
                events.put(("eof", "stderr"))

            readers = [threading.Thread(target=read_stdout, daemon=True),
                       threading.Thread(target=read_stderr, daemon=True)]
            for reader in readers:
                reader.start()
            open_streams = 2
            while open_streams:
                try:
                    kind, payload = events.get(timeout=0.5)
                except queue.Empty:
                    if self._cancel.is_set():
                        engines.stop(proc)
                    continue
                if kind == "eof":
                    open_streams -= 1
                elif kind == "segment":
                    yield "segment", payload
                elif kind == "language":
                    yield "info", {"language": payload[0], "language_probability": payload[1],
                                   "duration": duration}
                elif kind == "progress":
                    yield "progress", {"percent": payload}
            proc.wait()
            for reader in readers:
                reader.join(timeout=2)
            if self._cancel.is_set():
                raise _Cancelled()
            if proc.returncode != 0:
                raise AudioError(_engine_error_text(stderr_tail, proc.returncode))
        except _Cancelled:
            raise AudioError("Transcription cancelled.")
        finally:
            if proc is not None:
                engines.stop(proc)
                for stream in (proc.stdout, proc.stderr):
                    try:
                        stream.close()
                    except Exception:
                        pass
            self._set_proc(None)
            shutil.rmtree(workdir, ignore_errors=True)
            with self._lock:
                self.busy = False
                self.loaded_model_id = None
            self._work.release()


def _engine_error_text(stderr_lines, returncode):
    text = "\n".join(stderr_lines).lower()
    if "failed to read audio" in text or "input file(s) failed" in text:
        return "This file could not be read as audio. It may be damaged or use an unsupported format."
    if "failed to load model" in text or "failed to initialize whisper context" in text:
        return "whisper.cpp could not load this model. Uninstall it and install it again."
    if "bad_alloc" in text or "out of memory" in text or returncode in (-9, 137):
        return "Not enough memory to run this audio model. Try a smaller model or close other apps."
    last = stderr_lines[-1] if stderr_lines else ""
    return f"whisper.cpp stopped with an error (exit code {returncode}). {last[:200]}".strip()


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
    """Ask Ollama to release OCR/vision models before whisper.cpp runs (best effort)."""
    import json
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
