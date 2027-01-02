"""Minimal Ollama HTTP client built on the Python standard library."""

import json
import re
import base64
import threading
import time
from contextlib import contextmanager
from urllib import request as urlrequest
from urllib.error import HTTPError, URLError

DEFAULT_BASE_URL = "http://localhost:11434"
# Keep runner options identical to the terminal agent so switching between the
# web UI and the agent does not reload the model and evict its prompt cache.
from ..constants import DEFAULT_NUM_CTX, OCR_MODEL_ID, TOOL_ROUTER_MODEL_ID, normalize_num_ctx
# The main AI model serves chat, reasoning, tool calling and vision, so those
# tasks keep it loaded for the same time and no task unloads it under another.
# The dedicated OCR model is loaded on demand and kept for a short while so
# repeated OCR requests (for example PDF pages) reuse it.
DEFAULT_KEEP_ALIVE = "30m"
VISION_KEEP_ALIVE = "5m"
OCR_KEEP_ALIVE = "5m"
# One image request (vision or OCR) runs at a time. Images use far more
# prompt memory than text, so two at once can exhaust RAM on small machines.
# Chat is not gated: Ollama queues it on the same loaded model.
IMAGE_SLOT_WAIT_SECONDS = 180
_image_slot = threading.BoundedSemaphore(1)
_capability_cache = {}
_capability_lock = threading.Lock()
CAPABILITY_CACHE_SECONDS = 300
MODEL_NAME_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}\Z")


class OllamaError(Exception):
    """A user-facing Ollama failure."""


def normalize_base_url(base_url):
    return (base_url or DEFAULT_BASE_URL).strip().rstrip("/") or DEFAULT_BASE_URL


def valid_model_name(model):
    return isinstance(model, str) and MODEL_NAME_PATTERN.fullmatch(model.strip()) is not None


def model_options(base_url, timeout=1.5, installed_models=None):
    """Return only models currently installed in Ollama."""
    if installed_models is None:
        try:
            installed = list_models(base_url, timeout=timeout)
        except OllamaError:
            installed = []
    else:
        installed = installed_models

    choices = []
    known = set()
    for name in installed:
        if not valid_model_name(name) or name in known:
            continue
        choices.append({
            "id": name,
            "label": name,
            "note": "Installed in Ollama",
            "installed": True,
        })
        known.add(name)

    return choices


def canonical_model(name):
    """Ollama treats "name" and "name:latest" as the same model."""
    name = (name or "").strip()
    return name[: -len(":latest")] if name.endswith(":latest") else name


def full_model_name(name):
    """The name as Ollama lists it, with the implicit ":latest" tag spelled out."""
    name = (name or "").strip()
    if name and ":" not in name.rsplit("/", 1)[-1]:
        return f"{name}:latest"
    return name


def same_model(first, second):
    return bool(first) and bool(second) and canonical_model(first) == canonical_model(second)


def _is_memory_error(lowered):
    return any(marker in lowered for marker in (
        "more system memory", "out of memory", "insufficient memory", "not enough memory",
        "cudamalloc failed", "failed to allocate", "unable to allocate",
    ))


def _friendly_error(message, model=None):
    text = (message or "").strip()
    lowered = text.lower()
    if "not found" in lowered and "model" in lowered and model:
        if same_model(model, OCR_MODEL_ID):
            where = "Settings → OCR model"
        elif same_model(model, TOOL_ROUTER_MODEL_ID):
            where = "Settings → Tool router"
        else:
            where = "Settings → AI model"
        return f"{model} isn't installed in Ollama. Install it in {where}, or run: ollama pull {model}"
    if "connection refused" in lowered or "failed to connect" in lowered:
        return "Cannot reach Ollama. Start it with: ollama serve"
    if _is_memory_error(lowered):
        name = f"{model} " if model else "This model "
        return (
            f"{text} {name}needs more memory than this computer has free. Close other apps, "
            "pick a smaller main AI model (qwen3.5:2b) or a smaller context size in Settings, then try again."
        )
    return text or "Ollama returned an unknown error."


def list_models(base_url, timeout=4):
    """Return the names of locally installed Ollama models."""
    url = f"{normalize_base_url(base_url)}/api/tags"
    request = urlrequest.Request(url, headers={"Accept": "application/json"})
    try:
        with urlrequest.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
        names = [model.get("name", "") for model in payload.get("models", []) if model.get("name")]
        return list(dict.fromkeys(names))
    except HTTPError as error:
        raise OllamaError(f"Ollama responded with HTTP {error.code}.") from error
    except (URLError, TimeoutError, OSError) as error:
        raise OllamaError(
            f"Cannot reach Ollama at {normalize_base_url(base_url)}. "
            "Start it with: ollama serve"
        ) from error
    except ValueError as error:
        raise OllamaError("Ollama returned an invalid response.") from error


def model_capabilities(base_url, model, timeout=1.5):
    """Return the capabilities Ollama reports for *model* ("completion",
    "vision", "thinking", ...), or None when Ollama can't tell (offline, model
    not installed, or an older Ollama without the field).

    Successful answers are cached for a few minutes; they only change when the
    model itself is replaced.
    """
    name = (model or "").strip()
    if not name or not valid_model_name(name):
        return None
    key = (normalize_base_url(base_url), canonical_model(name))
    now = time.monotonic()
    with _capability_lock:
        cached = _capability_cache.get(key)
        if cached and now - cached[0] < CAPABILITY_CACHE_SECONDS:
            return cached[1]
    request = urlrequest.Request(
        f"{normalize_base_url(base_url)}/api/show",
        data=json.dumps({"model": name}).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urlrequest.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (HTTPError, URLError, TimeoutError, OSError, ValueError):
        return None
    capabilities = payload.get("capabilities")
    if not isinstance(capabilities, list):
        return None
    result = frozenset(item.strip().casefold() for item in capabilities if isinstance(item, str))
    with _capability_lock:
        _capability_cache[key] = (now, result)
    return result


def clear_capability_cache():
    with _capability_lock:
        _capability_cache.clear()


def supports_thinking(base_url, model, timeout=1.5):
    """Return True when Ollama reports the 'thinking' capability for *model*."""
    capabilities = model_capabilities(base_url, model, timeout=timeout)
    return bool(capabilities) and "thinking" in capabilities


def supports_images(base_url, model, timeout=1.5):
    """True/False when Ollama reports whether *model* accepts images; None if unknown."""
    capabilities = model_capabilities(base_url, model, timeout=timeout)
    if capabilities is None:
        return None
    return "vision" in capabilities


def running_models(base_url, timeout=1.5):
    """Names of the models Ollama currently holds in memory ([] if unknown)."""
    request = urlrequest.Request(f"{normalize_base_url(base_url)}/api/ps", headers={"Accept": "application/json"})
    try:
        with urlrequest.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (HTTPError, URLError, TimeoutError, OSError, ValueError):
        return []
    return [item.get("name") or item.get("model") for item in payload.get("models", []) if item.get("name") or item.get("model")]


def unload_model(base_url, model, timeout=10):
    """Ask Ollama to release *model* from memory now. Best effort; returns True on success."""
    if not valid_model_name(model or ""):
        return False
    request = urlrequest.Request(
        f"{normalize_base_url(base_url)}/api/generate",
        data=json.dumps({"model": model, "keep_alive": 0}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlrequest.urlopen(request, timeout=timeout) as response:
            response.read()
        return True
    except (HTTPError, URLError, TimeoutError, OSError):
        return False


def unload_models_except(base_url, keep, timeout=10):
    """Release every loaded model except *keep* (names compared with ":latest" folded)."""
    released = []
    for name in running_models(base_url):
        if not same_model(name, keep) and unload_model(base_url, name, timeout=timeout):
            released.append(name)
    return released


def preload_model(base_url, model, num_ctx=None, keep_alive=DEFAULT_KEEP_ALIVE, timeout=300):
    """Load a model runner without generating text, so interactive work can reuse it."""
    payload = {
        "model": model,
        "keep_alive": keep_alive,
        "stream": False,
        "options": {"num_ctx": normalize_num_ctx(num_ctx or DEFAULT_NUM_CTX)},
    }
    request = urlrequest.Request(
        f"{normalize_base_url(base_url)}/api/generate",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urlrequest.urlopen(request, timeout=timeout) as response:
            result = json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        detail = error.read().decode("utf-8", "replace")
        try:
            detail = json.loads(detail).get("error", detail)
        except ValueError:
            pass
        raise OllamaError(_friendly_error(str(detail or f"Ollama HTTP {error.code}."), model)) from error
    except (URLError, TimeoutError, OSError) as error:
        raise OllamaError(f"Cannot reach Ollama at {normalize_base_url(base_url)}. Make sure it is running.") from error
    except (UnicodeDecodeError, ValueError) as error:
        raise OllamaError("Ollama returned an invalid model warm-up response.") from error
    if not isinstance(result, dict):
        raise OllamaError("Ollama returned an invalid model warm-up response.")
    if result.get("error"):
        raise OllamaError(_friendly_error(str(result["error"]), model))


def delete_model(base_url, model, timeout=30):
    """Remove an installed model from Ollama's disk."""
    if not valid_model_name(model or ""):
        raise OllamaError("Model name is invalid.")
    request = urlrequest.Request(
        f"{normalize_base_url(base_url)}/api/delete",
        data=json.dumps({"model": model}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="DELETE",
    )
    try:
        with urlrequest.urlopen(request, timeout=timeout) as response:
            response.read()
    except HTTPError as error:
        detail = error.read().decode("utf-8", "replace")
        try:
            detail = json.loads(detail).get("error", detail)
        except ValueError:
            pass
        raise OllamaError(str(detail or f"Ollama HTTP {error.code}.")) from error
    except (URLError, TimeoutError, OSError) as error:
        raise OllamaError(f"Cannot reach Ollama at {normalize_base_url(base_url)}. Make sure it is running.") from error
    clear_capability_cache()


@contextmanager
def image_slot(wait=IMAGE_SLOT_WAIT_SECONDS):
    """Hold the single image-inference slot while a vision or OCR request runs."""
    if not _image_slot.acquire(timeout=wait):
        raise OllamaError("Another image is still being processed. Try again when it finishes.")
    try:
        yield
    finally:
        _image_slot.release()


def status(base_url):
    """Return a serializable connection status object."""
    base = normalize_base_url(base_url)
    try:
        models = list_models(base)
        return {
            "available": True,
            "url": base,
            "models": models,
            "error": None,
        }
    except OllamaError as error:
        return {
            "available": False,
            "url": base,
            "models": [],
            "error": str(error),
        }


def pull_model(base_url, model, timeout=1800):
    """Yield Ollama model pull progress records."""
    request = urlrequest.Request(
        f"{normalize_base_url(base_url)}/api/pull",
        data=json.dumps({"name": model, "stream": True}).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "application/x-ndjson"},
        method="POST",
    )
    try:
        with urlrequest.urlopen(request, timeout=timeout) as response:
            for raw in response:
                try:
                    event = json.loads(raw.decode("utf-8", "replace"))
                except ValueError:
                    continue
                if event.get("error"):
                    raise OllamaError(str(event["error"]))
                yield event
    except HTTPError as error:
        detail = error.read().decode("utf-8", "replace")
        try: detail = json.loads(detail).get("error", detail)
        except ValueError: pass
        raise OllamaError(str(detail or f"Ollama HTTP {error.code}.")) from error
    except (URLError, TimeoutError, OSError) as error:
        raise OllamaError(f"Cannot reach Ollama at {normalize_base_url(base_url)}. Make sure it is running.") from error


OCR_PROMPT = (
    "Transcribe all visible text in reading order. Preserve line breaks and table rows where possible. "
    "Return only the transcription; do not summarize."
)


def ocr_image(base_url, model, image_bytes, mime_type="image/png", timeout=300, num_ctx=None, think=False,
              keep_alive=OCR_KEEP_ALIVE):
    """Extract visible text from one image with an installed vision model.

    Pass the same ``keep_alive`` and ``num_ctx`` as chat when *model* is the
    shared AI model, so OCR reuses the loaded runner instead of reloading it.
    """
    if len(image_bytes) > 12 * 1024 * 1024:
        raise OllamaError("Image is too large for OCR (maximum 12 MB).")
    payload = {
        "model": model,
        "stream": False,
        "keep_alive": keep_alive,
        "messages": [{
            "role": "user",
            "content": OCR_PROMPT,
            "images": [base64.b64encode(image_bytes).decode("ascii")],
        }],
        "options": {"temperature": 0, "num_ctx": normalize_num_ctx(num_ctx or DEFAULT_NUM_CTX)},
    }
    if think is not None:
        payload["think"] = bool(think)
    try:
        with _open_chat_with_think_fallback(base_url, payload, timeout, model, accept="application/json") as response:
            result = json.loads(response.read().decode("utf-8"))
        if not isinstance(result, dict):
            raise OllamaError("Ollama returned an invalid OCR response.")
        if result.get("error"):
            raise OllamaError(_friendly_error(str(result["error"]), model))
        message = result.get("message") if isinstance(result.get("message"), dict) else {}
        text = (message.get("content") or "").strip()
        if not text: raise OllamaError("The OCR model found no text in this image.")
        return text
    except OllamaError:
        raise
    except (URLError, TimeoutError, OSError, ValueError) as error:
        raise OllamaError(f"OCR request failed: {error}") from error


def describe_image(base_url, model, image_bytes, prompt, mime_type="image/png", timeout=300, num_ctx=None, temperature=0.2, history=None, think=False, include_thinking=False, keep_alive=VISION_KEEP_ALIVE):
    """Ask a vision model about an image and yield answer chunks.

    ``history`` holds earlier turns about the same image as
    ``{"role": "user"|"assistant", "content": str}`` dicts. The image is
    attached to the first user turn so follow-up questions keep it in view.
    """
    if len(image_bytes) > 12 * 1024 * 1024:
        raise OllamaError("Image is too large (maximum 12 MB).")
    messages = [
        {"role": turn["role"], "content": turn["content"]}
        for turn in (history or [])
        if turn.get("role") in ("user", "assistant") and (turn.get("content") or "").strip()
    ]
    messages.append({
        "role": "user",
        "content": (prompt or "Describe this image clearly and accurately.").strip(),
    })
    first_user = next(message for message in messages if message["role"] == "user")
    first_user["images"] = [base64.b64encode(image_bytes).decode("ascii")]
    payload = {
        "model": model,
        "messages": messages,
        "stream": True,
        "keep_alive": keep_alive,
        "options": {"temperature": temperature, "num_ctx": normalize_num_ctx(num_ctx or DEFAULT_NUM_CTX)},
    }
    if think is not None:
        payload["think"] = bool(think)
    try:
        with _open_chat_with_think_fallback(base_url, payload, timeout, model, accept="application/x-ndjson") as response:
            for raw_line in response:
                line = raw_line.decode("utf-8", "replace").strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if event.get("error"):
                    raise OllamaError(_friendly_error(str(event["error"]), model))
                message = event.get("message") or {}
                thinking = message.get("thinking", "")
                if include_thinking and thinking:
                    yield {"type": "thinking", "text": thinking}
                content = message.get("content", "")
                if content:
                    yield content
                if event.get("done"):
                    break
    except OllamaError:
        raise
    except (URLError, TimeoutError, OSError) as error:
        raise OllamaError(f"Cannot reach Ollama at {normalize_base_url(base_url)}. Make sure it is running (ollama serve).") from error




def _open_chat_request(base_url, payload, timeout, accept):
    request = urlrequest.Request(
        f"{normalize_base_url(base_url)}/api/chat",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Accept": accept,
        },
        method="POST",
    )
    return urlrequest.urlopen(request, timeout=timeout)


def _open_chat_stream(base_url, payload, timeout):
    return _open_chat_request(base_url, payload, timeout, "application/x-ndjson")


def _open_chat_with_think_fallback(base_url, payload, timeout, model, accept="application/x-ndjson"):
    """Open an Ollama /api/chat response, stripping 'think' if the model rejects it."""
    def open_request(body):
        if accept == "application/x-ndjson":
            return _open_chat_stream(base_url, body, timeout)
        return _open_chat_request(base_url, body, timeout, accept)

    try:
        return open_request(payload)
    except HTTPError as error:
        detail = error.read().decode("utf-8", "replace").strip()
        if "think" in detail.casefold() and "support" in detail.casefold() and "think" in payload:
            fallback = dict(payload)
            fallback.pop("think")
            try:
                return open_request(fallback)
            except HTTPError as fallback_error:
                fallback_detail = fallback_error.read().decode("utf-8", "replace")
                try:
                    fallback_detail = json.loads(fallback_detail).get("error", "")
                except ValueError:
                    fallback_detail = ""
                raise OllamaError(
                    _friendly_error(fallback_detail or f"Ollama HTTP {fallback_error.code}.", model)
                ) from fallback_error
        try:
            detail = json.loads(detail).get("error", "")
        except ValueError:
            pass
        raise OllamaError(_friendly_error(detail or f"Ollama HTTP {error.code}.", model)) from error


def stream_chat(base_url, model, messages, temperature=0.7, timeout=300, include_thinking=False, think=False, num_ctx=None, metrics_callback=None):
    """Yield answer chunks, and optionally separate reasoning chunks."""
    request_started = time.perf_counter()

    def report_metrics(values):
        if callable(metrics_callback):
            metrics_callback(values)

    payload = {
        "model": model,
        "messages": messages,
        "stream": True,
        "keep_alive": DEFAULT_KEEP_ALIVE,
        "options": {"temperature": temperature, "num_ctx": normalize_num_ctx(num_ctx or DEFAULT_NUM_CTX)},
    }
    if think is not None:
        payload["think"] = bool(think)

    try:
        response = _open_chat_with_think_fallback(base_url, payload, timeout, model)
        report_metrics({
            "ollama_request_open_ms": round(
                (time.perf_counter() - request_started) * 1000, 2
            )
        })
        with response:
            def response_lines():
                if not callable(getattr(response, "read", None)):
                    iterator = iter(response)
                    first_line = next(iterator, None)
                    if first_line:
                        report_metrics({
                            "ollama_first_response_byte_ms": round(
                                (time.perf_counter() - request_started) * 1000, 2
                            ),
                            "ollama_first_event_ms": round(
                                (time.perf_counter() - request_started) * 1000, 2
                            ),
                        })
                        yield first_line
                    yield from iterator
                    return
                first_byte = response.read(1)
                if first_byte:
                    report_metrics({
                        "ollama_first_response_byte_ms": round(
                            (time.perf_counter() - request_started) * 1000, 2
                        )
                    })
                    first_line = first_byte + response.readline()
                    report_metrics({
                        "ollama_first_event_ms": round(
                            (time.perf_counter() - request_started) * 1000, 2
                        )
                    })
                    yield first_line
                yield from response

            first_thinking = True
            first_content = True
            for raw_line in response_lines():
                line = raw_line.decode("utf-8", "replace").strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if event.get("error"):
                    raise OllamaError(_friendly_error(str(event["error"]), model))
                message = event.get("message") or {}
                thinking = message.get("thinking", "")
                if include_thinking and thinking:
                    if first_thinking:
                        first_thinking = False
                        report_metrics({
                            "ollama_first_thinking_ms": round(
                                (time.perf_counter() - request_started) * 1000, 2
                            )
                        })
                    yield {"type": "thinking", "text": thinking}
                content = message.get("content", "")
                if content:
                    if first_content:
                        first_content = False
                        report_metrics({
                            "ollama_first_answer_text_ms": round(
                                (time.perf_counter() - request_started) * 1000, 2
                            )
                        })
                    yield content
                if event.get("done"):
                    report_metrics({
                        key: event[key]
                        for key in (
                            "total_duration", "load_duration", "prompt_eval_count",
                            "prompt_eval_duration", "eval_count", "eval_duration",
                        )
                        if key in event
                    })
                    break
    except HTTPError as error:
        detail = ""
        try:
            body = error.read().decode("utf-8", "replace")
            detail = json.loads(body).get("error", "")
        except (ValueError, OSError):
            detail = ""
        raise OllamaError(_friendly_error(detail or f"Ollama HTTP {error.code}.", model)) from error
    except OllamaError:
        raise
    except (URLError, TimeoutError, OSError) as error:
        raise OllamaError(
            f"Cannot reach Ollama at {normalize_base_url(base_url)}. "
            "Make sure it is running (ollama serve)."
        ) from error
