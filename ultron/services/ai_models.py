"""Main AI model and dedicated OCR model resolution.

The main AI model (one of the qwen3.5 tiers, or any installed Ollama model on
older setups) powers chat, reasoning, tool calling and visual understanding
(the Vision tab). OCR (image and scanned-PDF import) uses the dedicated
``openbmb/minicpm-ocr1.0`` model, managed separately so it loads only when OCR
is used and never depends on the main model choice.

Settings store the main model in ``default_model`` and the OCR model in
``ocr_model``. Model metadata lives in :mod:`ultron.constants`; this module
owns the resolution rules so the rest of the app does not hardcode models.
"""

from ..constants import AI_MODEL_LINEUP, DEFAULT_MODEL, OCR_MODEL, OCR_MODEL_ID, TOOL_ROUTER_MODEL, TOOL_ROUTER_MODEL_ID
from . import ollama

TASK_LABELS = {"chat": "Chat", "vision": "Vision", "ocr": "OCR"}
# The previous release always stored this fixed OCR default. Migration moves
# it to the new default; any other valid saved OCR model is kept as an
# explicit user preference.
LEGACY_OCR_MODEL_IDS = ("glm-ocr:q8_0",)


def lineup():
    return [dict(entry) for entry in AI_MODEL_LINEUP]


def lineup_entry(name):
    return next((dict(entry) for entry in AI_MODEL_LINEUP if ollama.same_model(entry["id"], name)), None)


def ai_model(settings):
    """The selected main AI model, or the default when the saved value is unusable."""
    value = (settings.get("default_model") or "").strip()
    return value if ollama.valid_model_name(value) else DEFAULT_MODEL


def ocr_model(settings=None):
    """The dedicated OCR model, independent of the main AI model.

    A valid saved ``ocr_model`` choice is preserved. Missing or invalid values
    use the current default, ``openbmb/minicpm-ocr1.0``.
    """
    value = ((settings or {}).get("ocr_model") or "").strip()
    return value if ollama.valid_model_name(value) else OCR_MODEL_ID


def task_model(settings, task):
    """The model that runs *task*: ``"chat"``, ``"vision"`` or ``"ocr"``."""
    return ocr_model(settings) if task == "ocr" else ai_model(settings)


def keep_alive(settings, task):
    """How long Ollama keeps the model loaded after a *task* request.

    Chat and Vision share the main model with chat's keep-alive so they reuse
    the loaded copy. The dedicated OCR model is loaded on demand and kept for
    a short while so a multi-page import reuses it, then Ollama releases it.
    """
    if task == "ocr":
        return ollama.OCR_KEEP_ALIVE
    return ollama.DEFAULT_KEEP_ALIVE


def specialist_models(settings):
    """Models that the Audio and Image tabs may unload to free memory.

    The main AI model is never listed: it is the chat model too. The dedicated
    OCR model is listed because it can be released when another engine needs
    the memory and reloaded on demand later.
    """
    return (ocr_model(settings),)


def image_model_problem(base_url, model):
    """Return a user-facing reason *model* can't take images, or None.

    Uses the capabilities Ollama reports. When Ollama can't tell (offline or
    not installed), returns None and the request itself reports the problem.
    """
    if ollama.supports_images(base_url, model) is False:
        return (
            f"{model} can't read images. Choose a main AI model that reads images "
            "(for example qwen3.5:2b) in Settings → AI engine."
        )
    return None


def ocr_model_problem(base_url, model):
    """Return a user-facing reason the OCR model can't read images, or None."""
    if ollama.supports_images(base_url, model) is False:
        return (
            f"{model} can't read images. Install or update the OCR model "
            "in Settings → OCR model."
        )
    return None


def missing_model_message(model):
    if ollama.same_model(model, OCR_MODEL_ID):
        return (
            f"{OCR_MODEL_ID} isn't installed yet (about {OCR_MODEL['download']}). "
            "Install it in Settings → OCR model."
        )
    if ollama.same_model(model, TOOL_ROUTER_MODEL_ID):
        return (
            f"{TOOL_ROUTER_MODEL_ID} isn't installed yet. Install it in Settings → "
            "Tool router, or the main model keeps handling tool calls."
        )
    entry = lineup_entry(model)
    size = f" (about {entry['download']})" if entry else ""
    return f"{model} isn't installed yet. Install it{size} in Settings → AI model."


def selector_options(installed_names, current):
    """Choices for the main AI model picker.

    The qwen3.5 lineup comes first, installed or not, so any tier can be
    picked and installed. Other installed Ollama models follow, so existing
    setups keep working, then the saved choice if it is none of these.
    """
    installed = {ollama.canonical_model(name) for name in installed_names}
    choices, known = [], set()
    for entry in AI_MODEL_LINEUP:
        is_installed = ollama.canonical_model(entry["id"]) in installed
        note = entry["description"]
        note += " · Installed" if is_installed else f" · Not installed · {entry['download']} download"
        choices.append({
            "id": entry["id"],
            "label": entry["id"],
            "note": note,
            "description": entry["description"],
            "installed": is_installed,
            "lineup": True,
        })
        known.add(ollama.canonical_model(entry["id"]))
    for name in installed_names:
        key = ollama.canonical_model(name)
        if ollama.valid_model_name(name) and key not in known:
            choices.append({"id": name, "label": name, "note": "Installed",
                            "installed": True, "lineup": False})
            known.add(key)
    if current and ollama.valid_model_name(current) and ollama.canonical_model(current) not in known:
        choices.append({"id": current, "label": current, "note": "Saved choice · not installed",
                        "installed": False, "lineup": False})
    for choice in choices:
        choice["selected"] = ollama.same_model(choice["id"], current)
    return choices


def lineup_status(installed_names, current):
    """One row per qwen3.5 tier for the Settings model list."""
    installed = {ollama.canonical_model(name) for name in installed_names}
    rows = []
    for entry in AI_MODEL_LINEUP:
        row = dict(entry)
        row["installed"] = ollama.canonical_model(entry["id"]) in installed
        row["selected"] = ollama.same_model(entry["id"], current)
        rows.append(row)
    return rows


def ocr_status(installed_names, selected=None):
    """The dedicated OCR model row for Settings and the status API."""
    installed = {ollama.canonical_model(name) for name in installed_names}
    model = (selected or OCR_MODEL_ID).strip()
    row = dict(OCR_MODEL)
    if not ollama.same_model(model, OCR_MODEL_ID):
        row.update({
            "id": model,
            "purpose": "Dedicated OCR and text extraction",
            "description": (
                "Saved OCR model. Runs separately from the main AI model and "
                "loads only when OCR is used."
            ),
            "download": "Selected model",
            "memory": "Loaded only while OCR runs",
            "context": "Configured context",
        })
    else:
        row["id"] = model
    row["installed"] = ollama.canonical_model(model) in installed
    return row


def router_model(settings=None):
    """The dedicated tool router model. It is always separate from the main AI model."""
    return TOOL_ROUTER_MODEL_ID


def router_status(installed_names):
    """The dedicated tool router row for Settings and the status API."""
    installed = {ollama.canonical_model(name) for name in installed_names}
    row = dict(TOOL_ROUTER_MODEL)
    row["installed"] = ollama.canonical_model(TOOL_ROUTER_MODEL_ID) in installed
    return row


def migrate_settings(db):
    """Move old model settings to the main model plus dedicated OCR model.

    * A missing or invalid main model is set to ``qwen3.5:2b``. A valid saved
      main model (including old MiniCPM or custom choices) is kept, so nothing
      the user selected changes silently.
    * The OCR default is ``openbmb/minicpm-ocr1.0``. The previous fixed
      default (``glm-ocr:q8_0``) is migrated to it. Any other valid saved OCR
      model is kept as an explicit user preference. No model is downloaded.
    * Any legacy ``vision_model`` value is cleared because Vision now uses the
      main AI model. Old model files on disk are left alone.

    Safe to run on every boot, settings save, and backup restore.
    """
    rows = {row["key"]: row["value"] for row in db.execute(
        "SELECT key, value FROM settings WHERE key IN ('default_model', 'ocr_model', 'vision_model')"
    ).fetchall()}

    def upsert(key, value):
        db.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    current = (rows.get("default_model") or "").strip()
    if not ollama.valid_model_name(current):
        upsert("default_model", DEFAULT_MODEL)
    saved_ocr = (rows.get("ocr_model") or "").strip()
    legacy_ocr = any(ollama.same_model(saved_ocr, model) for model in LEGACY_OCR_MODEL_IDS)
    if not ollama.valid_model_name(saved_ocr) or legacy_ocr:
        if not ollama.same_model(saved_ocr, OCR_MODEL_ID):
            upsert("ocr_model", OCR_MODEL_ID)
    if (rows.get("vision_model") or "").strip():
        upsert("vision_model", "")
