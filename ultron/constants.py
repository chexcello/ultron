"""Application-wide constants."""

APP_NAME = "ultron"
APP_VERSION = "0.1.0"

DEFAULT_MODEL = "gemma3:1b"

# Default Ollama models for image/scanned-PDF OCR and the Vision tab.
# Both can be changed in Settings to any installed model.
DEFAULT_OCR_MODEL = "openbmb/minicpm-ocr1.0"
DEFAULT_VISION_MODEL = "openbmb/minicpm-v4.6"
MARKET_REASONING_MODEL = "openbmb/minicpm5-2b"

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
    "default_model": DEFAULT_MODEL,
    "ocr_model": DEFAULT_OCR_MODEL,
    "vision_model": DEFAULT_VISION_MODEL,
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
