"""The unified AI model: one Ollama model for chat, vision and OCR.

Settings store a single choice, ``default_model``. Chat, the Vision tab and
OCR (image and scanned-PDF import) all resolve their model through
:func:`task_model`, so switching the AI model switches all three at once and
they share one loaded copy of it in Ollama.

``vision_model`` and ``ocr_model`` survive only as optional overrides for
installs that picked a separate model before the unified model existed. An
empty value (the default) means "use the AI model". Keeping the resolution in
this one module means a dedicated OCR engine can be added later by changing
:func:`task_model` alone.
"""

from ..constants import AI_MODEL_LINEUP, DEFAULT_MODEL
from . import ollama

OVERRIDE_KEYS = {"vision": "vision_model", "ocr": "ocr_model"}
TASK_LABELS = {"chat": "Chat", "vision": "Vision", "ocr": "OCR"}


def lineup():
    return [dict(entry) for entry in AI_MODEL_LINEUP]


def lineup_entry(name):
    return next((dict(entry) for entry in AI_MODEL_LINEUP if ollama.same_model(entry["id"], name)), None)


def ai_model(settings):
    """The selected AI model, or the default when the saved value is unusable."""
    value = (settings.get("default_model") or "").strip()
    return value if ollama.valid_model_name(value) else DEFAULT_MODEL


def override(settings, task):
    """A separate model saved for *task* ("vision" or "ocr"), or "" for none."""
    key = OVERRIDE_KEYS.get(task)
    value = (settings.get(key) or "").strip() if key else ""
    if not value or not ollama.valid_model_name(value) or ollama.same_model(value, ai_model(settings)):
        return ""
    return value


def overrides(settings):
    return {task: model for task in OVERRIDE_KEYS if (model := override(settings, task))}


def task_model(settings, task):
    """The model that runs *task*: "chat", "vision" or "ocr"."""
    return override(settings, task) or ai_model(settings)


def keep_alive(settings, task):
    """How long Ollama keeps the model loaded after a *task* request.

    The shared AI model keeps chat's keep-alive for every task, so a Vision or
    OCR request never unloads the model chat is about to use. A separate
    override model is released sooner, as before the unified model.
    """
    if task == "chat" or not override(settings, task):
        return ollama.DEFAULT_KEEP_ALIVE
    return ollama.OCR_KEEP_ALIVE if task == "ocr" else ollama.VISION_KEEP_ALIVE


def specialist_models(settings):
    """Override models that the Audio and Image tabs may unload to free memory.

    The AI model itself is never listed: it is the chat model too.
    """
    return tuple(dict.fromkeys(overrides(settings).values()))


def image_model_problem(base_url, model):
    """Return a user-facing reason *model* can't take images, or None.

    Uses the capabilities Ollama reports. When Ollama can't tell (offline or
    not installed), returns None and the request itself reports the problem.
    """
    if ollama.supports_images(base_url, model) is False:
        return (
            f"{model} can't read images. Choose a Qwen3.5 model as the AI model in Settings "
            "to use Vision and OCR."
        )
    return None


def missing_model_message(model):
    entry = lineup_entry(model)
    size = f" (about {entry['download']})" if entry else ""
    return f"{model} isn't installed yet. Install it{size} in Settings → AI model."


def selector_options(installed_names, current):
    """Choices for the AI model picker.

    The Qwen3.5 lineup comes first, installed or not, so any tier can be
    picked and installed. Other installed Ollama models follow, so existing
    setups keep working, then the saved choice if it is none of these.
    """
    installed = {ollama.canonical_model(name) for name in installed_names}
    choices, known = [], set()
    for entry in AI_MODEL_LINEUP:
        is_installed = ollama.canonical_model(entry["id"]) in installed
        choices.append({
            "id": entry["id"],
            "label": f"{entry['label']} ({entry['tier']})",
            "note": "Installed" if is_installed else f"Not installed · {entry['download']} download",
            "installed": is_installed,
            "lineup": True,
        })
        known.add(ollama.canonical_model(entry["id"]))
    for name in installed_names:
        key = ollama.canonical_model(name)
        if ollama.valid_model_name(name) and key not in known:
            choices.append({"id": name, "label": name, "note": "Installed · other model",
                            "installed": True, "lineup": False})
            known.add(key)
    if current and ollama.valid_model_name(current) and ollama.canonical_model(current) not in known:
        choices.append({"id": current, "label": current, "note": "Saved choice · not installed",
                        "installed": False, "lineup": False})
    for choice in choices:
        choice["selected"] = ollama.same_model(choice["id"], current)
    return choices


def lineup_status(installed_names, current):
    """One row per Qwen3.5 tier for the Settings model list."""
    installed = {ollama.canonical_model(name) for name in installed_names}
    rows = []
    for entry in AI_MODEL_LINEUP:
        row = dict(entry)
        row["installed"] = ollama.canonical_model(entry["id"]) in installed
        row["selected"] = ollama.same_model(entry["id"], current)
        rows.append(row)
    return rows


def migrate_settings(db):
    """Fold the old separate OCR/vision choices into the unified model.

    * An OCR or vision choice equal to the AI model is cleared: it already is
      the AI model.
    * Any other saved choice (including the old MiniCPM defaults) is kept as
      an override, so nothing a user relies on changes silently; Settings
      shows it with a one-click "use the AI model" option.
    * The AI model itself is never changed; new installs get Qwen3.5 2B from
      the defaults.

    Safe to run on every boot and after a backup restore.
    """
    rows = {row["key"]: row["value"] for row in db.execute(
        "SELECT key, value FROM settings WHERE key IN ('default_model', 'ocr_model', 'vision_model')"
    ).fetchall()}
    current = ai_model(rows)
    for key in OVERRIDE_KEYS.values():
        value = (rows.get(key) or "").strip()
        if value and (not ollama.valid_model_name(value) or ollama.same_model(value, current)):
            db.execute("UPDATE settings SET value = '' WHERE key = ?", (key,))
