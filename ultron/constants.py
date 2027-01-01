"""Application-wide constants."""

APP_NAME = "ultron"
APP_VERSION = "0.1.0"

# One AI model powers chat, vision (the Vision tab) and OCR (image and
# scanned-PDF import). This is the single place the model lineup is defined;
# Settings, the README and the website follow it. Sizes are Ollama's download
# sizes; memory figures are guidance for running the model at the default
# 8K context, not hard limits.
AI_MODEL_LINEUP = (
    {
        "id": "qwen3.5:2b",
        "label": "Qwen3.5 2B",
        "tier": "Recommended",
        "audience": "Everyday computers",
        "download": "2.7 GB",
        "memory": "8 GB RAM",
        "recommended": True,
    },
    {
        "id": "qwen3.5:4b",
        "label": "Qwen3.5 4B",
        "tier": "For stronger hardware",
        "audience": "Stronger computers",
        "download": "3.3 GB",
        "memory": "16 GB RAM",
        "recommended": False,
    },
    {
        "id": "qwen3.5:9b",
        "label": "Qwen3.5 9B",
        "tier": "For high-end hardware",
        "audience": "High-end computers",
        "download": "6.6 GB",
        "memory": "32 GB RAM, or a GPU with 8 GB+ VRAM",
        "recommended": False,
    },
)
DEFAULT_MODEL = AI_MODEL_LINEUP[0]["id"]

# Model context window (Ollama num_ctx). One shared setting is used by the web
# app and the terminal agent so both reuse the same loaded model.
DEFAULT_NUM_CTX = 8192
MIN_NUM_CTX = 2048
MAX_NUM_CTX = 131072
CONTEXT_SIZES = (2048, 4096, 8192, 16384, 32768, 65536, 131072)


def normalize_num_ctx(value, default=DEFAULT_NUM_CTX):
    """Return a valid context size, or the default for anything invalid.

    Accepts plain token counts ("16384") and the short form ("16k").
    """
    text = str(value if value is not None else "").strip().lower()
    multiplier = 1
    if text.endswith("k"):
        text, multiplier = text[:-1].strip(), 1024
    try:
        size = int(text) * multiplier
    except ValueError:
        return default
    return size if MIN_NUM_CTX <= size <= MAX_NUM_CTX else default


def format_num_ctx(size):
    size = int(size)
    return f"{size // 1024}K" if size % 1024 == 0 else str(size)


THEMES = ("dark", "oled", "light", "nord")
ACCENTS = ("violet", "emerald", "cyan", "amber", "rose", "monochrome")
FONTS = ("jetbrains", "sans", "plex")

DEFAULT_SETTINGS = {
    "operator_name": "Operator",
    # The AI model: chat, vision and OCR all use it.
    "default_model": DEFAULT_MODEL,
    # Optional separate models for OCR and vision, kept only for installs that
    # chose one before the unified model. Empty means "use the AI model".
    "ocr_model": "",
    "vision_model": "",
    # Local faster-whisper model for the Audio tab (not an Ollama model).
    "audio_model": "base",
    # Local stable-diffusion.cpp model for the Image tab (not an Ollama model).
    "image_model": "sdxs-512",
    # "auto" uses a GPU for audio transcription and image generation when one
    # is available; "off" keeps both on the CPU. Ollama manages its own GPU use.
    "gpu_acceleration": "auto",
    "ollama_url": "http://localhost:11434",
    "system_prompt": (
        "You are ultron, a local-first AI assistant running on the user's machine. "
        "Be concise, precise, and practical. Prefer plain language. "
        "If you do not know something, say so instead of inventing an answer."
    ),
    "use_memory": "1",
    "automatic_learning": "1",
    "memory_auto_extract": "1",
    "temperature": "0.7",
    "num_ctx": "8192",
    "theme": "dark",
    "accent": "cyan",
    "font": "jetbrains",
    "web_search_enabled": "1",
    "thinking_enabled": "0",
    "event_reminder_minutes": "10",
    "chat_send_key": "enter",
}

DOCUMENT_FORMATS = ("markdown", "text")
MAX_CHAT_ATTACHMENT_LENGTH = 30000
MEMORY_CATEGORIES = ("general", "fact", "preference", "project", "instruction")
NOTE_COLORS = ("default", "red", "orange", "yellow", "green", "teal", "blue", "purple", "pink", "gray")
