"""Single-file model downloads shared by the Audio and Image tabs.

whisper.cpp (GGML ``.bin``) and stable-diffusion.cpp (GGUF) both load one model
file, so a model here is exactly one file with a known size and SHA-256 taken
from its Hugging Face repository. :class:`ModelStore` owns one directory and one
catalog and handles:

* installing a model only when the user asks, with real byte progress,
* resuming an interrupted download from its ``.partial`` file,
* cancelling a download immediately,
* verifying size and SHA-256 before a model counts as installed, and
* uninstalling it again.

Nothing is ever downloaded automatically.
"""

import hashlib
import json
import os
import socket
import threading
import time
from urllib import error as urlerror
from urllib import request as urlrequest

MARKER_SUFFIX = ".ultron.json"
PARTIAL_SUFFIX = ".partial"
CHUNK_BYTES = 1024 * 1024
USER_AGENT = "ultron-model-manager/1.0"


class ModelError(Exception):
    """A user-facing model management failure."""


class _Cancelled(Exception):
    pass


def hf_url(repo, filename, revision="main"):
    """Direct download URL for one file of a Hugging Face repository."""
    endpoint = (os.environ.get("HF_ENDPOINT") or "https://huggingface.co").rstrip("/")
    return f"{endpoint}/{repo}/resolve/{revision}/{filename}"


def _download_error_text(error):
    text = str(error)
    lowered = text.lower()
    if isinstance(error, (urlerror.URLError, socket.timeout, TimeoutError, ConnectionError)) and not isinstance(
        error, urlerror.HTTPError
    ):
        return "Could not reach Hugging Face to download the model. Check your internet connection and try again."
    if isinstance(error, urlerror.HTTPError):
        if error.code == 404:
            return "The model file was not found on Hugging Face."
        return f"Hugging Face returned HTTP {error.code} while downloading the model. Try again later."
    if "no space left" in lowered:
        return "Not enough disk space to download this model."
    return f"The model download failed: {text or type(error).__name__}"


class ModelStore:
    """Catalog-driven model files under one directory, one download at a time.

    ``catalog`` maps model ids to dicts with at least ``label``, ``repo``,
    ``file``, ``size`` (bytes) and ``sha256``.
    """

    POLL_SECONDS = 0.5  # kept for callers that poll; downloads stream in a thread
    TIMEOUT_SECONDS = 30

    def __init__(self, catalog, error_cls=ModelError, kind="model"):
        self.catalog = catalog
        self.error_cls = error_cls
        self.kind = kind
        self._lock = threading.Lock()
        self._jobs = {}
        self._cancel = {}
        self._threads = {}

    # -- paths ---------------------------------------------------------------

    def valid(self, model_id):
        return isinstance(model_id, str) and model_id in self.catalog

    def path(self, root, model_id):
        return os.path.join(root, self.catalog[model_id]["file"])

    def partial_path(self, root, model_id):
        return self.path(root, model_id) + PARTIAL_SUFFIX

    def marker_path(self, root, model_id):
        return self.path(root, model_id) + MARKER_SUFFIX

    # -- install state -------------------------------------------------------

    def read_marker(self, root, model_id):
        try:
            with open(self.marker_path(root, model_id), encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def is_installed(self, root, model_id):
        """True when the file exists with the verified size and SHA-256 marker."""
        if not self.valid(model_id):
            return False
        meta = self.catalog[model_id]
        marker = self.read_marker(root, model_id)
        if not marker or marker.get("sha256") != meta["sha256"]:
            return False
        try:
            return os.path.getsize(self.path(root, model_id)) == meta["size"]
        except OSError:
            return False

    def installed(self, root):
        return [model_id for model_id in self.catalog if self.is_installed(root, model_id)]

    # -- downloads -----------------------------------------------------------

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
        if not self.valid(model_id):
            raise self.error_cls(f"Unknown {self.kind}.")
        label = self.catalog[model_id]["label"]
        if self.is_installed(root, model_id):
            raise self.error_cls(f"{label} is already installed.")
        with self._lock:
            busy = next((mid for mid, job in self._jobs.items() if job["status"] == "downloading"), None)
            if busy:
                raise self.error_cls(
                    f"{self.catalog[busy]['label']} is already downloading. Wait for it or cancel it first."
                )
            cancel = threading.Event()
            self._cancel[model_id] = cancel
            self._jobs[model_id] = {"status": "downloading", "downloaded": 0,
                                    "total": self.catalog[model_id]["size"], "error": None,
                                    "started_at": time.time()}
        thread = threading.Thread(target=self._run, args=(root, model_id, cancel), daemon=True)
        with self._lock:
            self._threads[model_id] = thread
        thread.start()
        return self.get(model_id)

    def cancel(self, model_id):
        with self._lock:
            job = self._jobs.get(model_id)
            if not job or job["status"] != "downloading":
                return False
            event = self._cancel.get(model_id)
        if event is not None:
            event.set()
        return True

    def wait(self, model_id, timeout=None):
        """Join a download thread (used by tests and shutdown)."""
        with self._lock:
            thread = self._threads.get(model_id)
        if thread is not None:
            thread.join(timeout)

    def _open(self, url, offset):
        headers = {"User-Agent": USER_AGENT}
        if offset:
            headers["Range"] = f"bytes={offset}-"
        req = urlrequest.Request(url, headers=headers)
        return urlrequest.urlopen(req, timeout=self.TIMEOUT_SECONDS)

    def _run(self, root, model_id, cancel):
        meta = self.catalog[model_id]
        final = self.path(root, model_id)
        partial = self.partial_path(root, model_id)
        total = meta["size"]
        try:
            os.makedirs(root, exist_ok=True)
            digest = hashlib.sha256()
            offset = 0
            if os.path.isfile(partial):
                offset = os.path.getsize(partial)
                if offset > total:
                    os.unlink(partial)
                    offset = 0
                else:
                    # Resume: hash what is already on disk first.
                    with open(partial, "rb") as handle:
                        for block in iter(lambda: handle.read(CHUNK_BYTES), b""):
                            if cancel.is_set():
                                raise _Cancelled()
                            digest.update(block)
            self._update(model_id, downloaded=offset)

            if offset < total:
                response = self._open(meta.get("url") or hf_url(meta["repo"], meta["file"]), offset)
                with response:
                    status = getattr(response, "status", None) or response.getcode()
                    if offset and status != 206:
                        # Server ignored the range request: start over.
                        offset = 0
                        digest = hashlib.sha256()
                    mode = "ab" if offset else "wb"
                    with open(partial, mode) as handle:
                        downloaded = offset
                        while True:
                            if cancel.is_set():
                                raise _Cancelled()
                            block = response.read(CHUNK_BYTES)
                            if not block:
                                break
                            handle.write(block)
                            digest.update(block)
                            downloaded += len(block)
                            if downloaded > total:
                                raise self.error_cls("The download is larger than expected. Try installing again.")
                            self._update(model_id, downloaded=downloaded)
            if cancel.is_set():
                raise _Cancelled()

            size = os.path.getsize(partial)
            if size != total:
                raise self.error_cls(
                    f"Download stopped early ({size} of {total} bytes). Click Install to resume."
                )
            if digest.hexdigest() != meta["sha256"]:
                os.unlink(partial)
                raise self.error_cls("Downloaded model failed verification (SHA-256 mismatch). Try installing again.")
            os.replace(partial, final)
            with open(self.marker_path(root, model_id), "w", encoding="utf-8") as handle:
                json.dump({"model": model_id, "repo": meta.get("repo"), "file": meta["file"],
                           "size": total, "sha256": meta["sha256"], "installed_at": time.time()}, handle)
            self._update(model_id, status="installed", downloaded=total, error=None)
        except _Cancelled:
            for path in (partial,):
                try:
                    os.unlink(path)
                except OSError:
                    pass
            self._update(model_id, status="cancelled", error=None)
        except self.error_cls as error:
            # Keep the partial file so the next install resumes it.
            self._update(model_id, status="failed", error=str(error))
        except Exception as error:  # network and disk errors
            self._update(model_id, status="failed", error=_download_error_text(error))
        finally:
            with self._lock:
                self._cancel.pop(model_id, None)

    # -- removal -------------------------------------------------------------

    def uninstall(self, root, model_id):
        """Delete the model file, marker and any partial download."""
        if not self.valid(model_id):
            raise self.error_cls(f"Unknown {self.kind}.")
        if self.active() == model_id:
            raise self.error_cls("This model is still downloading. Cancel the download first.")
        existed = False
        for path in (self.path(root, model_id), self.marker_path(root, model_id), self.partial_path(root, model_id)):
            try:
                os.unlink(path)
                existed = True
            except FileNotFoundError:
                pass
        return existed

    # -- rows for the UI ------------------------------------------------------

    def rows(self, root, engine_ok, loaded_id=None):
        rows = []
        for model_id, meta in self.catalog.items():
            job = self.get(model_id)
            installed = self.is_installed(root, model_id)
            if job and job["status"] == "downloading":
                state = "downloading"
            elif installed:
                state = "installed"
            elif not engine_ok:
                state = "unavailable"
            else:
                state = "not_installed"
            partial = 0
            if not installed:
                try:
                    partial = os.path.getsize(self.partial_path(root, model_id))
                except OSError:
                    partial = 0
            rows.append({
                "id": model_id,
                "label": meta["label"],
                "note": meta["note"],
                "approx_mb": max(1, round(meta["size"] / (1024 * 1024))),
                "size": meta["size"],
                "file": meta["file"],
                "state": state,
                "installed": installed,
                "partial_bytes": partial,
                "loaded": loaded_id == model_id,
                "download": job,
            })
        return rows
