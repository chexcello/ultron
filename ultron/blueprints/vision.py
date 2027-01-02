"""Vision tab: ask the AI model about an uploaded image."""

import base64
import json

from flask import Blueprint, Response, jsonify, render_template, request, stream_with_context

from ..helpers import get_settings
from ..services import ai_models, ollama
from ..services.image_prep import MAX_IMAGE_SIDE, prepare_image

bp = Blueprint("vision", __name__)

MAX_IMAGE_BYTES = 12 * 1024 * 1024
MAX_PROMPT_LENGTH = 4000
MAX_HISTORY_TURNS = 20
MAX_HISTORY_CHARS = 24000
ALLOWED_MIME = {"image/png", "image/jpeg", "image/webp"}
EXT_TO_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}


@bp.get("/vision")
def index():
    settings = get_settings()
    vision_model = ai_models.task_model(settings, "vision")
    thinking_supported = ollama.supports_thinking(settings.get("ollama_url"), vision_model)
    return render_template(
        "vision.html",
        page="vision",
        page_title="Vision",
        vision_model=vision_model,
        image_problem=ai_models.image_model_problem(settings.get("ollama_url"), vision_model),
        thinking_supported=thinking_supported,
        max_image_side=MAX_IMAGE_SIDE,
    )


@bp.post("/api/vision/warm")
def warm_model():
    settings = get_settings()
    model = ai_models.task_model(settings, "vision")
    base_url = settings.get("ollama_url", "http://localhost:11434")
    problem = ai_models.image_model_problem(base_url, model)
    if problem:
        return jsonify(error=problem), 400
    try:
        with ollama.image_slot():
            ollama.preload_model(
                base_url,
                model,
                num_ctx=settings.get("num_ctx"),
                keep_alive=ai_models.keep_alive(settings, "vision"),
            )
    except ollama.OllamaError as error:
        return jsonify(error=str(error)), 503
    return jsonify(ready=True, model=model)


def _parse_history(raw):
    """Validate earlier turns sent by the Vision tab for a follow-up question."""
    if not raw:
        return []
    try:
        turns = json.loads(raw)
    except ValueError as error:
        raise ValueError("Conversation history is not valid.") from error
    if not isinstance(turns, list):
        raise ValueError("Conversation history is not valid.")
    history = []
    for turn in turns[-MAX_HISTORY_TURNS:]:
        if not isinstance(turn, dict):
            continue
        role = turn.get("role")
        content = turn.get("content")
        if role not in ("user", "assistant") or not isinstance(content, str) or not content.strip():
            continue
        history.append({"role": role, "content": content.strip()})
    # Keep the most recent turns that fit, so a long thread cannot crowd out the image.
    total = 0
    kept = []
    for turn in reversed(history):
        total += len(turn["content"])
        if total > MAX_HISTORY_CHARS:
            break
        kept.append(turn)
    kept.reverse()
    while kept and kept[0]["role"] != "user":
        kept.pop(0)
    return kept


@bp.post("/api/vision/ask")
def ask():
    uploaded = request.files.get("image")
    prompt = (request.form.get("prompt") or "").strip()
    if not uploaded or not uploaded.filename:
        return jsonify(error="Choose an image to analyze."), 400
    if not prompt:
        prompt = "Describe this image clearly and accurately. If there is text, transcribe it."
    if len(prompt) > MAX_PROMPT_LENGTH:
        return jsonify(error=f"Prompt must be {MAX_PROMPT_LENGTH} characters or fewer."), 400
    try:
        history = _parse_history(request.form.get("history"))
    except ValueError as error:
        return jsonify(error=str(error)), 400

    filename = uploaded.filename.lower()
    mime = uploaded.mimetype or ""
    if mime not in ALLOWED_MIME:
        for ext, mapped in EXT_TO_MIME.items():
            if filename.endswith(ext):
                mime = mapped
                break
    if mime not in ALLOWED_MIME:
        return jsonify(error="Unsupported image type. Use PNG, JPG, or WebP."), 400

    payload = uploaded.read()
    if not payload:
        return jsonify(error="The selected image is empty."), 400
    if len(payload) > MAX_IMAGE_BYTES:
        return jsonify(error="Image is too large (maximum 12 MB)."), 400

    settings = get_settings()
    model = ai_models.task_model(settings, "vision")
    base_url = settings.get("ollama_url", "http://localhost:11434")
    problem = ai_models.image_model_problem(base_url, model)
    if problem:
        return jsonify(error=problem), 400
    keep_alive = ai_models.keep_alive(settings, "vision")
    num_ctx = settings.get("num_ctx")
    temperature = min(max(float(settings.get("temperature", "0.7")), 0.0), 2.0)
    thinking = (request.form.get("thinking") or "").strip().lower() in ("1", "true", "yes", "on")

    def generate():
        yield "event: meta\ndata: " + json.dumps({"model": model}, ensure_ascii=False) + "\n\n"
        chunks = []
        try:
            image, image_mime = prepare_image(payload, mime)
            with ollama.image_slot():
                for token in ollama.describe_image(
                    base_url=base_url,
                    model=model,
                    image_bytes=image,
                    prompt=prompt,
                    mime_type=image_mime,
                    num_ctx=num_ctx,
                    temperature=temperature,
                    history=history,
                    think=thinking,
                    include_thinking=thinking,
                    keep_alive=keep_alive,
                ):
                    if isinstance(token, dict) and token.get("type") == "thinking":
                        yield "event: thinking\ndata: " + json.dumps({"text": token.get("text", "")}, ensure_ascii=False) + "\n\n"
                    elif isinstance(token, str) and token:
                        chunks.append(token)
                        yield "event: token\ndata: " + json.dumps({"token": token}, ensure_ascii=False) + "\n\n"
        except ollama.OllamaError as error:
            yield "event: error\ndata: " + json.dumps({"error": str(error)}, ensure_ascii=False) + "\n\n"
            return
        answer = "".join(chunks).strip()
        if not answer:
            yield "event: error\ndata: " + json.dumps({"error": "The AI model returned no answer."}, ensure_ascii=False) + "\n\n"
            return
        yield "event: done\ndata: " + json.dumps({"answer": answer, "model": model}, ensure_ascii=False) + "\n\n"

    response = Response(stream_with_context(generate()), mimetype="text/event-stream")
    response.headers["Cache-Control"] = "no-cache"
    response.headers["X-Accel-Buffering"] = "no"
    return response
