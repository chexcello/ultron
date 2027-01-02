"""Settings, local engine status, and data export."""

import json
import os
from datetime import datetime
from urllib.parse import urlparse

from flask import (
    Blueprint,
    Response,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    stream_with_context,
    url_for,
)

from ..constants import (
    ACCENTS,
    APP_VERSION,
    CONTEXT_SIZES,
    DEFAULT_SETTINGS,
    FONTS,
    THEMES,
    format_num_ctx,
    normalize_num_ctx,
)
from ..db import get_db
from ..helpers import clear_settings_cache, get_settings, now_str
from ..services import ai_models, audio, hardware, imagegen, ollama, tool_router

bp = Blueprint("settings", __name__)

TABLES = (
    "conversations",
    "document_folders",
    "documents",
    "notes",
    "document_versions",
    "projects",
    "messages",
    "events",
    "tasks",
    "notifications",
    "memories",
    "experiences",
    "learning_history",
    "evolution_runs",
    "evolution_signals",
    "evolution_proposals",
    "evolution_logs",
    "project_documents",
    "project_conversations",
    "research_reports",
)


def _pretty_size(size):
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


def _upsert(db, key, value):
    db.execute(
        """
        INSERT INTO settings (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (key, str(value)),
    )


def _context_size_options(current):
    sizes = set(CONTEXT_SIZES)
    sizes.add(normalize_num_ctx(current))
    return [
        {"value": size, "label": f"{format_num_ctx(size)} tokens"
         + (" — default" if size == DEFAULT_SETTINGS_NUM_CTX else "")}
        for size in sorted(sizes)
    ]


DEFAULT_SETTINGS_NUM_CTX = normalize_num_ctx(DEFAULT_SETTINGS["num_ctx"])


@bp.get("/settings")
def index():
    db = get_db()
    settings = get_settings()
    base_url = settings.get("ollama_url")
    status = ollama.status(base_url)
    installed = status["models"]
    # The saved AI model is shown as saved, even when it isn't installed yet;
    # it is never swapped for another model behind the user's back.
    default_model = ai_models.ai_model(settings)
    counts = {
        table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in TABLES
    }
    database_path = current_app.config["DATABASE"]
    try:
        database_size = _pretty_size(os.path.getsize(database_path))
    except OSError:
        database_size = "unknown"

    return render_template(
        "settings.html",
        page="settings",
        page_title="Settings",
        ollama_online=status["available"],
        default_model=default_model,
        ai_model_options=ai_models.selector_options(installed, default_model),
        ai_lineup=ai_models.lineup_status(installed, default_model),
        ai_model_installed=any(ollama.same_model(name, default_model) for name in installed),
        ocr_model=ai_models.ocr_model(settings),
        ocr_status=ai_models.ocr_status(installed, ai_models.ocr_model(settings)),
        router_status=ai_models.router_status(installed),
        image_problem=ai_models.image_model_problem(base_url, default_model) if status["available"] else None,
        context_sizes=_context_size_options(settings.get("num_ctx")),
        num_ctx=normalize_num_ctx(settings.get("num_ctx")),
        counts=counts,
        database_path=database_path,
        database_size=database_size,
        app_version=APP_VERSION,
        audio_status=audio.model_statuses(current_app.config["AUDIO_MODELS_DIR"]),
        audio_model=settings.get("audio_model") if audio.valid_model_id(settings.get("audio_model")) else audio.DEFAULT_AUDIO_MODEL,
        image_status=imagegen.model_statuses(current_app.config["IMAGE_MODELS_DIR"]),
        image_model=settings.get("image_model") if imagegen.valid_model_id(settings.get("image_model")) else imagegen.DEFAULT_IMAGE_MODEL,
        gpu_acceleration=hardware.normalize_mode(settings.get("gpu_acceleration")),
        thinking_supported=ollama.supports_thinking(base_url, default_model),
        image_device=imagegen.device_status(use_gpu=hardware.gpu_allowed(settings)),
    )


@bp.post("/settings")
def save():
    form = request.form
    errors = []

    operator_name = (form.get("operator_name") or "").strip() or DEFAULT_SETTINGS["operator_name"]
    if len(operator_name) > 80:
        operator_name = operator_name[:80]

    # The main AI model: any valid Ollama name, normally one of the qwen3.5 tiers.
    # A missing field keeps the saved choice. A different model must already
    # be installed in Ollama; it is only downloaded from the Install button.
    saved = get_settings()
    previous_model = ai_models.ai_model(saved)
    model = (form.get("default_model") or previous_model).strip()
    if not ollama.valid_model_name(model):
        errors.append("AI model must be a valid Ollama model name.")
        model = previous_model

    raw_url = (form.get("ollama_url") or DEFAULT_SETTINGS["ollama_url"]).strip().rstrip("/")
    if raw_url and "://" not in raw_url:
        raw_url = f"http://{raw_url}"
    parsed_url = urlparse(raw_url)
    if parsed_url.scheme not in ("http", "https") or not parsed_url.netloc:
        errors.append("Ollama URL must be a valid http:// or https:// address.")
        ollama_url = DEFAULT_SETTINGS["ollama_url"]
    else:
        ollama_url = raw_url

    if not errors and not ollama.same_model(model, previous_model):
        try:
            installed_models = ollama.list_models(ollama_url, timeout=1.5)
        except ollama.OllamaError:
            errors.append("Ollama is offline. Start it and test the connection before changing the AI model.")
        else:
            if not any(ollama.same_model(model, name) for name in installed_models):
                errors.append(f"{model} isn't installed in Ollama. Install it before selecting it as the AI model.")
                model = previous_model

    try:
        temperature = float(form.get("temperature", "0.7"))
        temperature = max(0.0, min(2.0, temperature))
    except (TypeError, ValueError):
        temperature = 0.7

    # A missing field keeps the saved size; an invalid one is rejected.
    raw_num_ctx = form.get("num_ctx")
    if raw_num_ctx is None or not str(raw_num_ctx).strip():
        num_ctx = normalize_num_ctx(get_settings().get("num_ctx"))
    else:
        num_ctx = normalize_num_ctx(raw_num_ctx, default=None)
        if num_ctx is None:
            errors.append("Context size must be between 2048 and 131072 tokens.")

    system_prompt = (form.get("system_prompt") or "").strip()
    if len(system_prompt) > 4000:
        system_prompt = system_prompt[:4000]

    use_memory = "1" if form.get("use_memory") == "1" else "0"
    automatic_learning = "1" if form.get("automatic_learning") == "1" else "0"
    memory_auto_extract = "1" if form.get("memory_auto_extract") == "1" else "0"

    theme = form.get("theme") or DEFAULT_SETTINGS["theme"]
    if theme not in THEMES:
        theme = DEFAULT_SETTINGS["theme"]

    accent = form.get("accent") or DEFAULT_SETTINGS["accent"]
    if accent not in ACCENTS:
        accent = DEFAULT_SETTINGS["accent"]

    font = form.get("font") or DEFAULT_SETTINGS["font"]
    if font not in FONTS:
        font = DEFAULT_SETTINGS["font"]

    chat_send_key = form.get("chat_send_key") or DEFAULT_SETTINGS["chat_send_key"]
    if chat_send_key not in ("enter", "ctrl_enter"):
        chat_send_key = DEFAULT_SETTINGS["chat_send_key"]

    web_search_enabled = "1" if form.get("web_search_enabled") == "1" else "0"
    thinking_enabled = "1" if form.get("thinking_enabled") == "1" else "0"
    try:
        event_reminder_minutes = int(form.get("event_reminder_minutes", get_settings().get("event_reminder_minutes", "10")))
    except (TypeError, ValueError):
        event_reminder_minutes = 10
    if event_reminder_minutes not in (0, 5, 10, 15, 30, 60):
        event_reminder_minutes = 10

    # Default Whisper size for the Audio tab; a missing field keeps the saved one.
    audio_model = (form.get("audio_model") or get_settings().get("audio_model") or audio.DEFAULT_AUDIO_MODEL).strip()
    if not audio.valid_model_id(audio_model):
        audio_model = audio.DEFAULT_AUDIO_MODEL
    # Default stable-diffusion.cpp model for the Image tab.
    image_model = (form.get("image_model") or get_settings().get("image_model") or imagegen.DEFAULT_IMAGE_MODEL).strip()
    if not imagegen.valid_model_id(image_model):
        image_model = imagegen.DEFAULT_IMAGE_MODEL

    # GPU use for the Audio and Image tabs; a missing field keeps the saved choice.
    gpu_acceleration = hardware.normalize_mode(
        form.get("gpu_acceleration") or get_settings().get("gpu_acceleration"))

    wants_json = request.is_json or "application/json" in request.headers.get("Accept", "")

    if errors:
        if wants_json:
            return jsonify(ok=False, error="; ".join(errors)), 400
        for message in errors:
            flash(message, "error")
        return redirect(url_for("settings.index"))

    db = get_db()
    _upsert(db, "operator_name", operator_name)
    _upsert(db, "default_model", model)
    _upsert(db, "ocr_model", ai_models.ocr_model(saved))
    _upsert(db, "vision_model", "")
    ai_models.migrate_settings(db)
    _upsert(db, "ollama_url", ollama_url)
    _upsert(db, "temperature", temperature)
    _upsert(db, "num_ctx", num_ctx)
    _upsert(db, "system_prompt", system_prompt)
    _upsert(db, "use_memory", use_memory)
    _upsert(db, "automatic_learning", automatic_learning)
    _upsert(db, "memory_auto_extract", memory_auto_extract)
    _upsert(db, "theme", theme)
    _upsert(db, "accent", accent)
    _upsert(db, "font", font)
    _upsert(db, "chat_send_key", chat_send_key)
    _upsert(db, "web_search_enabled", web_search_enabled)
    _upsert(db, "thinking_enabled", thinking_enabled)
    _upsert(db, "event_reminder_minutes", event_reminder_minutes)
    _upsert(db, "audio_model", audio_model)
    _upsert(db, "image_model", image_model)
    _upsert(db, "gpu_acceleration", gpu_acceleration)
    db.commit()
    clear_settings_cache()

    # Only the selected AI model should stay in memory: release the one it
    # replaced so the two are never resident together.
    if not ollama.same_model(model, previous_model):
        ollama.unload_model(ollama_url, previous_model, timeout=5)

    if wants_json:
        return jsonify(ok=True, message="Settings saved locally.")

    flash("Settings saved locally.", "success")
    return redirect(url_for("settings.index"))


@bp.post("/settings/reset")
def reset_everything():
    """Delete all workspace records and restore the default settings."""
    db = get_db()
    # Defaults include qwen3.5:2b and openbmb/minicpm-ocr1.0; nothing downloads.
    reset_settings = dict(DEFAULT_SETTINGS)
    try:
        for table in reversed(TABLES):
            db.execute(f"DELETE FROM {table}")
        db.execute("DELETE FROM settings")
        for key, value in reset_settings.items():
            _upsert(db, key, value)
        db.commit()
    except Exception:
        db.rollback()
        raise
    clear_settings_cache()
    return jsonify(ok=True, message="Workspace data and settings have been reset.")


@bp.get("/api/ollama/status")
def ollama_status():
    configured_url = get_settings().get("ollama_url", DEFAULT_SETTINGS["ollama_url"])
    requested_url = (request.args.get("url") or "").strip() or configured_url
    result = ollama.status(requested_url)
    result["options"] = ollama.model_options(
        requested_url,
        installed_models=result["models"],
    )
    current = ai_models.ai_model(get_settings())
    result["ai_options"] = ai_models.selector_options(result["models"], current)
    result["lineup"] = ai_models.lineup_status(result["models"], current)
    result["ocr"] = ai_models.ocr_status(result["models"], ai_models.ocr_model(get_settings()))
    result["router"] = ai_models.router_status(result["models"])
    result["checked_at"] = datetime.now().strftime("%H:%M:%S")
    return jsonify(result)


@bp.post("/api/ollama/pull")
def ollama_pull():
    data = request.get_json(silent=True) or {}
    model = data.get("model")
    settings = get_settings()
    # Installs happen only from an explicit click: a qwen3.5 tier, the saved
    # main AI model, or the dedicated OCR model. Updating an installed model
    # is fine too.
    permitted = {entry["id"] for entry in ai_models.lineup()}
    permitted.add(ai_models.ai_model(settings))
    permitted.add(ai_models.ocr_model(settings))
    permitted.add(ai_models.router_model(settings))
    permitted = {ollama.canonical_model(name) for name in permitted}
    base_url = settings.get("ollama_url", DEFAULT_SETTINGS["ollama_url"])
    if ollama.valid_model_name(model) and ollama.canonical_model(model) not in permitted:
        try:
            if any(ollama.same_model(model, name) for name in ollama.list_models(base_url, timeout=1.5)):
                permitted.add(ollama.canonical_model(model))
        except ollama.OllamaError:
            pass
    if not ollama.valid_model_name(model) or ollama.canonical_model(model) not in permitted:
        return jsonify(
            error="Only qwen3.5:2b, qwen3.5:4b, qwen3.5:9b, the configured AI model, openbmb/minicpm-ocr1.0, or qwen3.5:0.8b can be installed here."
        ), 400

    def generate():
        try:
            for event in ollama.pull_model(base_url, model):
                yield "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"
            ollama.clear_capability_cache()
            tool_router.clear_availability_cache()
            yield "event: done\ndata: {}\n\n"
        except ollama.OllamaError as error:
            yield "event: error\ndata: " + json.dumps({"error": str(error)}, ensure_ascii=False) + "\n\n"

    response = Response(stream_with_context(generate()), mimetype="text/event-stream")
    response.headers["Cache-Control"] = "no-cache"
    response.headers["X-Accel-Buffering"] = "no"
    return response


@bp.post("/api/ollama/remove")
def ollama_remove():
    """Delete a qwen3.5 tier or the OCR model from Ollama's disk.

    The selected main AI model is never removed: pick another one and save first.
    """
    data = request.get_json(silent=True) or {}
    model = (data.get("model") or "").strip()
    settings = get_settings()
    is_ocr = ollama.same_model(model, ai_models.ocr_model(settings))
    is_router = ollama.same_model(model, ai_models.router_model(settings))
    if not is_ocr and not is_router and not ai_models.lineup_entry(model):
        return jsonify(
            error="Only qwen3.5:2b, qwen3.5:4b, qwen3.5:9b, openbmb/minicpm-ocr1.0, or qwen3.5:0.8b can be removed here."
        ), 400
    if not is_ocr and ollama.same_model(model, ai_models.ai_model(settings)):
        return jsonify(error="This is your main AI model. Pick another model and save before removing it."), 400
    base_url = settings.get("ollama_url", DEFAULT_SETTINGS["ollama_url"])
    try:
        ollama.unload_model(base_url, model, timeout=5)
        ollama.delete_model(base_url, model)
    except ollama.OllamaError as error:
        return jsonify(error=str(error)), 502
    tool_router.clear_availability_cache()
    return jsonify(ok=True, message=f"{model} removed.")


@bp.get("/settings/export")
def export_data():
    db = get_db()
    payload = {
        "application": "ultron",
        "version": APP_VERSION,
        "exported_at": now_str(),
        "settings": {
            row["key"]: row["value"]
            for row in db.execute("SELECT key, value FROM settings").fetchall()
        },
        "data": {},
    }
    for table in TABLES:
        order = "" if table in ("project_documents", "project_conversations") else " ORDER BY id ASC"
        rows = db.execute(f"SELECT * FROM {table}{order}").fetchall()
        payload["data"][table] = [dict(row) for row in rows]

    body = json.dumps(payload, indent=2, ensure_ascii=False)
    filename = f"ultron-backup-{datetime.now().strftime('%Y%m%d-%H%M')}.json"
    response = Response(body, mimetype="application/json")
    response.headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


@bp.post("/settings/restore")
def restore():
    uploaded = request.files.get("backup_file")
    if not uploaded or not uploaded.filename:
        flash("Please select a JSON backup file to restore.", "error")
        return redirect(url_for("settings.index"))

    try:
        payload = json.loads(uploaded.read().decode("utf-8", "replace"))
    except Exception as error:
        flash(f"Invalid backup file format: {error}", "error")
        return redirect(url_for("settings.index"))

    if (
        not isinstance(payload, dict)
        or payload.get("application") != "ultron"
        or not isinstance(payload.get("data"), dict)
    ):
        flash("File is not a valid Ultron workspace backup archive.", "error")
        return redirect(url_for("settings.index"))

    db = get_db()
    data = payload.get("data", {})
    try:
        # Atomic restore inside a transaction
        # Clear tables in reverse dependency order
        for table in reversed(TABLES):
            db.execute(f"DELETE FROM {table}")

        # Insert records for each table
        for table in TABLES:
            records = data.get(table, [])
            if not records:
                continue
            cols = list(records[0].keys())
            placeholders = ", ".join("?" for _ in cols)
            col_names = ", ".join(f'"{c}"' for c in cols)
            for rec in records:
                db.execute(
                    f"INSERT INTO {table} ({col_names}) VALUES ({placeholders})",
                    [rec.get(c) for c in cols],
                )

        # Restore settings
        backup_settings = payload.get("settings", {})
        for k, v in backup_settings.items():
            _upsert(db, k, v)
        # Backups from older setups carry separate OCR and vision choices;
        # migrate them in the same way as at startup.
        ai_models.migrate_settings(db)

        db.commit()
        clear_settings_cache()
        flash("Workspace data and settings restored successfully from backup.", "success")
    except Exception as error:
        db.rollback()
        flash(f"Restore failed: {error}", "error")

    return redirect(url_for("settings.index"))
