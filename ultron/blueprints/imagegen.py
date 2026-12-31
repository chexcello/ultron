"""Image tab: generate images locally with stable-diffusion.cpp."""

import json

from flask import (Blueprint, Response, abort, current_app, jsonify, render_template, request, send_file,
                   stream_with_context)

from ..constants import DEFAULT_SETTINGS
from ..helpers import get_settings
from ..services import hardware, imagegen
from ..services.audio import unload_ollama_specialists

bp = Blueprint("imagegen", __name__)


def image_root():
    return current_app.config["IMAGE_MODELS_DIR"]


def output_dir():
    return current_app.config["GENERATED_IMAGES_DIR"]


def _selected_model(settings=None):
    settings = settings or get_settings()
    model_id = settings.get("image_model") or imagegen.DEFAULT_IMAGE_MODEL
    return model_id if imagegen.valid_model_id(model_id) else imagegen.DEFAULT_IMAGE_MODEL


@bp.get("/image")
def index():
    status = imagegen.model_statuses(image_root())
    return render_template(
        "imagegen.html",
        page="image",
        page_title="Image Gen",
        image_status=status,
        installed=[row for row in status["models"] if row["installed"]],
        selected_model=_selected_model(),
        sizes=imagegen.SIZES,
        samplers=imagegen.SAMPLERS,
        max_steps=imagegen.MAX_STEPS,
        device=imagegen.device_status(use_gpu=hardware.gpu_allowed(get_settings())),
    )


@bp.get("/api/image/models")
def models():
    status = imagegen.model_statuses(image_root())
    status["selected"] = _selected_model()
    return jsonify(status)


@bp.post("/api/image/models/<model_id>/install")
def install(model_id):
    try:
        job = imagegen.downloads.start(image_root(), model_id)
    except imagegen.ImageGenError as error:
        return jsonify(error=str(error)), 400
    return jsonify(ok=True, download=job)


@bp.post("/api/image/models/<model_id>/cancel")
def cancel(model_id):
    if not imagegen.valid_model_id(model_id):
        return jsonify(error="Unknown image model."), 400
    if not imagegen.downloads.cancel(model_id):
        return jsonify(error="That model is not downloading."), 400
    return jsonify(ok=True)


@bp.post("/api/image/models/<model_id>/uninstall")
def uninstall(model_id):
    try:
        removed = imagegen.uninstall(image_root(), model_id)
    except imagegen.ImageGenError as error:
        return jsonify(error=str(error)), 400
    if not removed:
        return jsonify(error="That model is not installed."), 400
    return jsonify(ok=True)


def _sse(name, payload):
    return f"event: {name}\ndata: " + json.dumps(payload, ensure_ascii=False) + "\n\n"


def _public(record):
    record = dict(record)
    record["url"] = f"/image/files/{record['id']}.png"
    return record


@bp.post("/api/image/generate")
def generate():
    data = request.get_json(silent=True) or {}
    settings = get_settings()
    model_id = (data.get("model") or "").strip() or _selected_model(settings)
    root = image_root()
    try:
        imagegen.check_ready(root, model_id)
        options = imagegen.parse_options(model_id, data)
    except imagegen.ImageGenError as error:
        return jsonify(error=str(error)), 400

    base_url = settings.get("ollama_url", DEFAULT_SETTINGS["ollama_url"])
    specialists = (
        settings.get("ocr_model", DEFAULT_SETTINGS["ocr_model"]),
        settings.get("vision_model", DEFAULT_SETTINGS["vision_model"]),
    )
    target = output_dir()

    def stream():
        try:
            yield _sse("meta", {"model": model_id, "label": imagegen.IMAGE_MODELS[model_id]["label"],
                                "seed": options["seed"], "steps": options["steps"]})
            for kind, payload in imagegen.runtime.generate(
                root, model_id, options, target,
                before_load=lambda: unload_ollama_specialists(base_url, specialists),
                use_gpu=hardware.gpu_allowed(settings),
            ):
                if kind == "image":
                    yield _sse("done", {"image": _public(payload)})
                else:
                    yield _sse(kind, payload)
        except imagegen.ImageGenError as error:
            yield _sse("error", {"error": str(error)})

    response = Response(stream_with_context(stream()), mimetype="text/event-stream")
    response.headers["Cache-Control"] = "no-cache"
    response.headers["X-Accel-Buffering"] = "no"
    return response


@bp.post("/api/image/generate/cancel")
def cancel_generation():
    if not imagegen.runtime.cancel():
        return jsonify(error="No image is being generated."), 400
    return jsonify(ok=True)


@bp.get("/api/image/gallery")
def gallery():
    return jsonify(images=[_public(record) for record in imagegen.list_images(output_dir())])


@bp.delete("/api/image/gallery/<image_id>")
def delete(image_id):
    if not imagegen.delete_image(output_dir(), image_id):
        return jsonify(error="That image was not found."), 404
    return jsonify(ok=True)


@bp.get("/image/files/<image_id>.png")
def image_file(image_id):
    if not imagegen.valid_image_id(image_id):
        abort(404)
    path = imagegen.image_file(output_dir(), image_id)
    try:
        return send_file(path, mimetype="image/png", max_age=3600,
                         download_name=f"ultron-{image_id}.png")
    except FileNotFoundError:
        abort(404)
