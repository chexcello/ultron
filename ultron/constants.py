"""Application-wide constants."""

APP_NAME = "ultron"
APP_VERSION = "0.1.0"

DEFAULT_MODEL = "gemma3:1b"

THEMES = ("dark", "oled", "light", "nord")
ACCENTS = ("violet", "emerald", "cyan", "amber", "rose", "monochrome")
FONTS = ("jetbrains", "sans", "plex")

DEFAULT_SETTINGS = {
    "operator_name": "Operator",
    "default_model": DEFAULT_MODEL,
    "ocr_model": "openbmb/minicpm-ocr1.0",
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
    "theme": "dark",
    "accent": "violet",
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
