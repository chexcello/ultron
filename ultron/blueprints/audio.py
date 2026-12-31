"""Audio tab: transcribe recordings locally with whisper.cpp."""

import json
import os

from flask import Blueprint, Response, current_app, jsonify, render_template, request, stream_with_context

from ..constants import DEFAULT_SETTINGS
from ..helpers import get_settings
from ..services import audio

bp = Blueprint("audio", __name__)


def audio_root():
    return current_app.config["AUDIO_MODELS_DIR"]


def _selected_model(settings=None):
    settings = settings or get_settings()
    model_id = settings.get("audio_model") or audio.DEFAULT_AUDIO_MODEL
    return model_id if audio.valid_model_id(model_id) else audio.DEFAULT_AUDIO_MODEL


@bp.get("/audio")
def index():
    instance_path = audio_root()
    status = audio.model_statuses(instance_path)
    return render_template(
        "audio.html",
        page="audio",
        page_title="Audio",
        audio_status=status,
        installed=[row for row in status["models"] if row["installed"]],
        selected_model=_selected_model(),
        accept=",".join(audio.AUDIO_EXTENSIONS) + ",audio/*",
        max_mb=audio.MAX_AUDIO_BYTES // (1024 * 1024),
    )


@bp.get("/api/audio/models")
def models():
    status = audio.model_statuses(audio_root())
    status["selected"] = _selected_model()
    return jsonify(status)


@bp.post("/api/audio/models/<model_id>/install")
def install(model_id):
    try:
        job = audio.downloads.start(audio_root(), model_id)
    except audio.AudioError as error:
        return jsonify(error=str(error)), 400
    return jsonify(ok=True, download=job)


@bp.post("/api/audio/models/<model_id>/cancel")
def cancel(model_id):
    if not audio.valid_model_id(model_id):
        return jsonify(error="Unknown audio model."), 400
    if not audio.downloads.cancel(model_id):
        return jsonify(error="That model is not downloading."), 400
    return jsonify(ok=True)


@bp.post("/api/audio/transcribe/cancel")
def cancel_transcription():
    if not audio.runtime.cancel():
        return jsonify(error="No transcription is running."), 400
    return jsonify(ok=True)


@bp.post("/api/audio/models/<model_id>/uninstall")
def uninstall(model_id):
    try:
        removed = audio.uninstall(audio_root(), model_id)
    except audio.AudioError as error:
        return jsonify(error=str(error)), 400
    if not removed:
        return jsonify(error="That model is not installed."), 400
    return jsonify(ok=True)


def _sse(name, payload):
    return f"event: {name}\ndata: " + json.dumps(payload, ensure_ascii=False) + "\n\n"


@bp.post("/api/audio/transcribe")
def transcribe():
    # Recordings are much larger than the app-wide 16 MB upload limit.
    request.max_content_length = audio.MAX_AUDIO_BYTES
    uploaded = request.files.get("audio")
    if not uploaded or not uploaded.filename:
        return jsonify(error="Choose an audio file to transcribe."), 400

    settings = get_settings()
    model_id = (request.form.get("model") or "").strip() or _selected_model(settings)
    instance_path = audio_root()
    try:
        audio.check_ready(instance_path, model_id)
        path = audio.save_upload_to_temp(uploaded)
    except audio.AudioError as error:
        return jsonify(error=str(error)), 400

    base_url = settings.get("ollama_url", DEFAULT_SETTINGS["ollama_url"])
    specialists = (
        settings.get("ocr_model", DEFAULT_SETTINGS["ocr_model"]),
        settings.get("vision_model", DEFAULT_SETTINGS["vision_model"]),
    )

    def generate():
        texts = []
        try:
            yield _sse("meta", {"model": model_id, "label": audio.AUDIO_MODELS[model_id]["label"]})
            for kind, payload in audio.runtime.transcribe(
                instance_path,
                model_id,
                path,
                before_load=lambda: audio.unload_ollama_specialists(base_url, specialists),
            ):
                if kind == "segment":
                    texts.append(payload["text"])
                yield _sse(kind, payload)
            text = "\n".join(texts).strip()
            if not text:
                yield _sse("error", {"error": "No speech was recognized in this recording."})
                return
            yield _sse("done", {"text": text, "model": model_id})
        except audio.AudioError as error:
            yield _sse("error", {"error": str(error), "partial": "\n".join(texts)})
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass

    response = Response(stream_with_context(generate()), mimetype="text/event-stream")
    response.headers["Cache-Control"] = "no-cache"
    response.headers["X-Accel-Buffering"] = "no"
    return response
