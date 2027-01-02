"""Shared lightweight AI tool router for the web app and the terminal agent.

One small model (``qwen3.5:0.8b``) only decides which available tools to use
and extracts their arguments as compact JSON. It never writes user-facing
answers and never executes a tool itself. Both environments build their own
:class:`ToolRegistry` from their own tools, so the router can never select a
tool that is not available in the current environment.

Performance rules:

* Ordinary conversation is skipped by a cheap local check. No model call.
* The router is called only when a request can need a tool.
* Its prompt is compact, its response budget is tiny, and it reuses the
  loaded model with a short keep-alive.
* A repeated unchanged request reuses the cached route decision.
* A timeout or invalid output returns ``fallback`` so the existing main-model
  tool calling path continues unchanged.
"""

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
import json
import re
import threading
import time
from urllib import request as urlrequest
from urllib.error import HTTPError, URLError

from ..constants import TOOL_ROUTER_MODEL_ID
from . import ollama

ROUTER_KEEP_ALIVE = "30m"
_MISSING = object()
ROUTER_NUM_CTX = 2048
ROUTER_TIMEOUT_SECONDS = 20.0
ROUTER_MAX_TOKENS = 256
MAX_ROUTED_TOOLS = 6
ROUTE_CACHE_SECONDS = 120
ROUTE_CACHE_SIZE = 64
DUPLICATE_MUTATION_SECONDS = 120
AVAILABILITY_CACHE_SECONDS = 30
CANDIDATE_CACHE_SIZE = 32


@dataclass(frozen=True)
class ToolSpec:
    name: str
    summary: str
    properties: tuple = ()
    required: tuple = ()
    mutating: bool = False
    read_only: bool = False


class ToolRegistry:
    """The tools available in one environment (web or agent)."""

    def __init__(self, name, specs):
        self.name = name
        self._tools = {spec.name: spec for spec in specs}
        self._cache_key = None
        self._prompt_cache = None
        self._schema_cache = None

    def __len__(self):
        return len(self._tools)

    def names(self):
        return tuple(self._tools)

    def get(self, name):
        return self._tools.get(name)

    def specs(self):
        return tuple(self._tools.values())

    def signature(self):
        return (self.name, tuple(sorted(self._tools)))

    def cache_key(self):
        if self._cache_key is None:
            self._cache_key = (
                self.name,
                tuple(
                    (spec.name, spec.summary, spec.properties, spec.required,
                     spec.mutating, spec.read_only)
                    for spec in self._tools.values()
                ),
            )
        return self._cache_key


@dataclass
class RoutePlan:
    status: str
    calls: tuple = ()
    clarify: str = ""
    reason: str = ""
    router_ms: float = 0.0
    cached: bool = False


class _RouterReply(str):
    def __new__(cls, text, meta=None):
        reply = super().__new__(cls, text)
        reply.meta = meta or {}
        return reply


_caches_lock = threading.RLock()
_availability_lock = threading.Lock()
_call_context = threading.local()
_route_cache = OrderedDict()
_recent_mutations = OrderedDict()
_availability_cache = {}
_candidate_cache = OrderedDict()
_inflight_requests = {}
_counters = {}
_latencies = []
_model_meta = {}


class _Inflight:
    __slots__ = ("event", "plan")

    def __init__(self):
        self.event = threading.Event()
        self.plan = None


def reset_state():
    """Clear caches and metrics. Used by tests and benchmarks."""
    with _caches_lock:
        _route_cache.clear()
        _recent_mutations.clear()
        _availability_cache.clear()
        _candidate_cache.clear()
        _inflight_requests.clear()
        _counters.clear()
        _latencies.clear()
        _model_meta.clear()


def _count(name, amount=1):
    with _caches_lock:
        _counters[name] = _counters.get(name, 0) + amount


def metrics():
    """Return a snapshot of router counters and latency values."""
    with _caches_lock:
        snapshot = dict(_counters)
        values = list(_latencies)
        meta = {key: tuple(value) for key, value in _model_meta.items()}
    if values:
        ordered = sorted(values)
        snapshot["router_latency_ms_avg"] = round(sum(values) / len(values), 2)
        snapshot["router_latency_ms_max"] = round(max(values), 2)
        snapshot["router_latency_ms_p50"] = round(ordered[len(ordered) // 2], 2)
    for key, (total, maximum, count) in meta.items():
        snapshot[f"router_{key}_avg"] = round(total / max(1, count), 2)
        snapshot[f"router_{key}_max"] = round(maximum, 2)
    snapshot["router_latency_samples"] = len(values)
    return snapshot


def _record_latency(value):
    with _caches_lock:
        _latencies.append(float(value))
        if len(_latencies) > 500:
            del _latencies[: len(_latencies) - 500]


def _record_model_meta(meta):
    if not isinstance(meta, dict):
        return
    values = {}
    for source, target in (
        ("load_duration", "load_ms"),
        ("prompt_eval_duration", "prompt_eval_ms"),
        ("eval_duration", "eval_ms"),
        ("total_duration", "total_ms"),
    ):
        raw = meta.get(source)
        if isinstance(raw, (int, float)):
            values[target] = float(raw) / 1_000_000
    if isinstance(meta.get("prompt_eval_count"), (int, float)):
        values["prompt_tokens"] = float(meta["prompt_eval_count"])
    if isinstance(meta.get("eval_count"), (int, float)):
        values["eval_tokens"] = float(meta["eval_count"])
    with _caches_lock:
        if values.get("load_ms", 0) >= 25:
            _counters["router_model_loads"] = _counters.get("router_model_loads", 0) + 1
        for key, value in values.items():
            total, maximum, count = _model_meta.get(key, (0.0, 0.0, 0))
            _model_meta[key] = (total + value, max(maximum, value), count + 1)


def registry_from_schemas(name, schemas, read_only_names=(), mutating_names=(), max_summary=86):
    """Build a registry from Ollama/OpenAI style tool schemas."""
    read_only_names = set(read_only_names)
    mutating_names = set(mutating_names)
    specs = []
    for tool in schemas:
        function = tool.get("function") or {}
        tool_name = function.get("name") or ""
        if not tool_name:
            continue
        description = (function.get("description") or "").strip()
        summary = re.split(r"(?<=[.!?])\s+", description, maxsplit=1)[0].strip()
        if len(summary) > max_summary:
            summary = summary[: max_summary - 1].rstrip() + "…"
        parameters = function.get("parameters") or {}
        properties = tuple(
            (key, (value or {}).get("type", "string"))
            for key, value in (parameters.get("properties") or {}).items()
        )
        required = tuple(parameters.get("required") or ())
        mutating = tool_name in mutating_names or tool_name not in read_only_names
        specs.append(ToolSpec(
            name=tool_name,
            summary=summary,
            properties=properties,
            required=required,
            mutating=mutating,
            read_only=tool_name in read_only_names,
        ))
    return ToolRegistry(name, specs)


# ---------------------------------------------------------------------------
# Lightweight routing gate (no model call)
# ---------------------------------------------------------------------------

_CONVERSATIONAL_ONLY = re.compile(
    r"^(?:(?:hi|hello|hey|hiya|yo|thanks|thank you|thx|ok|okay|sure|yes|no|nope|"
    r"great|nice|cool|awesome|bye|goodbye|good morning|good afternoon|good night|"
    r"please|how are you|how's it going|what's up)(?:[\s,.!?]+|$))+$",
    re.IGNORECASE,
)
_MATH_ONLY = re.compile(r"^[\s\d+\-*/().^%]+$")
_GENERAL_KNOWLEDGE = re.compile(
    r"^\s*(?:(?:please\s+)?(?:can you\s+|could you\s+)?(?:explain|describe|define|"
    r"compare|summarize|tell me about|what is|what are|what does|who is|who was|"
    r"when did|where is|why (?:is|does|do)|how (?:does|do|did|come))\b)",
    re.IGNORECASE,
)
_CREATIVE_REQUEST = re.compile(
    r"\b(?:joke|poem|story|essay|song|haiku|recipe|greeting|letter|riddle)\b",
    re.IGNORECASE,
)
_REQUEST_MARKER = re.compile(
    r"^\s*(?:please\s+|kindly\s+)?(?:(?:can|could|would|will)\s+you\s+(?:please\s+)?|"
    r"i\s+(?:want|need|would like)\s+you\s+to\s+|help\s+me\s+)?",
    re.IGNORECASE,
)
_ACTION_START = re.compile(
    r"^(?:add|create|make|put|set|schedule|book|remind|remember|save|take|write|"
    r"update|change|edit|modify|delete|remove|archive|restore|open|show|list|find|"
    r"search|look\s+up|tell\s+me|give\s+me|read|check|organize|organise|plan|draft|"
    r"research|pin|unpin|mark|complete|finish|move|rename|share|export|import|backup|"
    r"restore|reset|turn\s+on|turn\s+off|enable|disable|run|execute|inspect|fix|debug|"
    r"build|implement|refactor|test|commit|stage|push|pull|install|start|stop|copy|"
    r"download|use|browse|jot|note|capture|register|cancel|reschedule|track|assign|"
    r"review|analyze|analyse|summarize|report)\b",
    re.IGNORECASE,
)
_FOLLOW_UP_REFERENCE = re.compile(
    r"\b(?:it|its|that|this|them|those|these|one|first|second|third|last|same|"
    r"again|above|previous|earlier|another|next|thing|things|discussed|said)\b",
    re.IGNORECASE,
)

_WEB_TOOL_SIGNALS = re.compile(
    r"\b(?:calendar|events?|appointments?|meetings?|agenda|schedule|tasks?|to[-\s]?dos?|"
    r"reminders?|projects?|notes?|documents?|docs?|library|reports?|memor(?:y|ies)|"
    r"settings?|experiences?|evolution|learning history|research reports?|"
    r"conversations?|chat history|web search|search the web|search online|"
    r"search the internet|browse|fetch (?:the )?(?:page|url|website)|"
    r"(?:my|our)\s+(?:calendar|tasks?|projects?|notes?|documents?|memor(?:y|ies)|"
    r"settings?|experiences?|library)|https?://\S+)\b",
    re.IGNORECASE,
)
_AGENT_TOOL_SIGNALS = re.compile(
    r"(?:https?://\S+|\b[\w.-]+/[\w./-]+\b|\b[\w-]+\.(?:py|js|ts|tsx|jsx|json|md|txt|"
    r"html|css|scss|yml|yaml|toml|ini|cfg|sh|bash|zsh|sql|c|cpp|h|hpp|go|rs|java|"
    r"rb|php|xml|csv|log|lock|env)\b|"
    r"\b(?:file|files|folder|folders|directory|directories|path|paths|project|projects|"
    r"repo|repository|codebase|source|git|branch|commit|staged?|diff|push|pull|merge|"
    r"stash|tag|remote|blame|terminal|shell|command|commands|script|program|app|"
    r"function|functions|class|classes|method|methods|test|tests|suite|bug|bugs|error|"
    r"traceback|import|package|library|module|process|processes|system|disk|storage|"
    r"environment|todo|todos|code|refactor|debug|python|javascript|typescript|"
    r"node|npm|pip|makefile|dockerfile|readme|config|settings?|workspace)\b)",
    re.IGNORECASE,
)


def has_follow_up_reference(text):
    return bool(_FOLLOW_UP_REFERENCE.search(text or ""))


def needs_routing(text, *, environment, has_context=False):
    """Return True when a request can need workspace or agent tools.

    This is a cheap local decision. It never calls a model. Clearly
    conversational, arithmetic, general-knowledge, and creative requests are
    skipped. Requests with environment tool signals, follow-up references to
    earlier tool context, or an action request are routed.
    """
    value = (text or "").strip()
    if not value:
        return False
    if _MATH_ONLY.match(value):
        return False
    if _CONVERSATIONAL_ONLY.match(value):
        return False

    if environment == "agent":
        signals = _AGENT_TOOL_SIGNALS.search(value)
    else:
        signals = _WEB_TOOL_SIGNALS.search(value)
    if signals:
        return True

    if has_context and has_follow_up_reference(value):
        return True

    if _CREATIVE_REQUEST.search(value) or _GENERAL_KNOWLEDGE.search(value):
        return False

    marker = _REQUEST_MARKER.match(value)
    remainder = value[marker.end():].strip() if marker else value
    if marker and marker.end() > 0 and remainder:
        return True
    if _ACTION_START.match(remainder):
        return True
    return False


# ---------------------------------------------------------------------------
# Router model call
# ---------------------------------------------------------------------------

def _availability_key(base_url):
    return ollama.normalize_base_url(base_url)


def clear_availability_cache():
    with _caches_lock:
        _availability_cache.clear()


def available(base_url, *, lister=None, timeout=1.0, use_cache=True):
    """Return True when the router model is installed in Ollama."""
    key = _availability_key(base_url)
    if use_cache:
        with _caches_lock:
            cached = _availability_cache.get(key)
            if cached and time.monotonic() - cached[0] < AVAILABILITY_CACHE_SECONDS:
                return cached[1]
    with _availability_lock:
        # Another request may have filled the cache while this one waited.
        if use_cache:
            with _caches_lock:
                cached = _availability_cache.get(key)
                if cached and time.monotonic() - cached[0] < AVAILABILITY_CACHE_SECONDS:
                    return cached[1]
        try:
            list_models = lister or ollama.list_models
            try:
                installed = list_models(base_url, timeout=timeout)
            except TypeError:
                installed = list_models(base_url)
        except Exception:
            installed = []
        found = any(ollama.same_model(name, TOOL_ROUTER_MODEL_ID) for name in installed or ())
        if use_cache:
            with _caches_lock:
                _availability_cache[key] = (time.monotonic(), found)
        _count("availability_checks")
        return found


def _trim_text(value, limit):
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _router_schema(registry):
    cached = getattr(registry, "_schema_cache", None)
    if cached is not None:
        return cached
    names = list(registry.names())
    schema = {
        "type": "object",
        "properties": {
            "tools": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "enum": names},
                        "arguments": {"type": "object"},
                        "depends_on": {"type": "array"},
                    },
                    "required": ["name", "arguments"],
                },
            },
            "clarify": {"type": "string"},
        },
        "required": ["tools", "clarify"],
    }
    registry._schema_cache = schema
    return schema


def _context_lines(context):
    lines = []
    for item in list(context or ())[-4:]:
        role = str(item.get("role") or "user")
        if role not in ("user", "assistant"):
            continue
        text = _trim_text(item.get("content") or item.get("text"), 400)
        if text:
            lines.append(f"{role}: {text}")
    return lines


_TITLE_CLAUSE = re.compile(
    r"\b(?:called|titled|named)\s+(?:'[^']*'|\"[^\"]*\"|.+?)(?=\s+(?:and|then)\b|[,.!?;]|$)",
    re.IGNORECASE,
)
_WEB_CATEGORY_RULES = (
    ("calendar", re.compile(
        r"\b(?:calendar|events?|appointments?|meetings?|agenda|schedule|"
        r"reschedul\w*|remind\w*)\b", re.IGNORECASE)),
    ("task", re.compile(
        r"\b(?:tasks?|to[- ]?dos?|assignments?|deadlines?|priorit(?:y|ies)|"
        r"due\s+(?:today|tomorrow|this\s+week|soon))\b|\bremind\s+me\b", re.IGNORECASE)),
    ("project", re.compile(r"\bprojects?\b", re.IGNORECASE)),
    ("note", re.compile(
        r"\bnotes?\b|\b(?:jot|write)\s+(?:this|it)?\s*down\b|"
        r"\bwhat did i (?:write|note|save)\b", re.IGNORECASE)),
    ("document", re.compile(r"\b(?:documents?|docs?|docx|pdfs?)\b", re.IGNORECASE)),
    ("library", re.compile(
        r"\b(?:library|workspace\s+search|search\s+(?:my\s+|the\s+)?"
        r"(?:workspace|library|everything)|find\s+(?:in|across)\s+(?:my|the)\s+"
        r"(?:workspace|library)|where did i (?:write|save|note))\b", re.IGNORECASE)),
    ("memory", re.compile(
        r"\b(?:memor(?:y|ies)|remember|forget|preferences?|personal facts?)\b|"
        r"\bsave (?:this|that)\b", re.IGNORECASE)),
    ("report", re.compile(r"\b(?:reports?|deep research)\b", re.IGNORECASE)),
    ("settings", re.compile(
        r"\b(?:settings?|theme|accent color|font|temperature|operator name|"
        r"system prompt|thinking mode|automatic learning|memory auto extract|"
        r"web search enabled|use memory|reminder minutes)\b", re.IGNORECASE)),
    ("evolution", re.compile(
        r"\b(?:evolution|experiences?|workflows?|learning history|approaches?)\b",
        re.IGNORECASE)),
    ("web", re.compile(
        r"https?://|\b(?:web search|search\s+(?:the\s+)?(?:web|online|internet)|"
        r"browse|fetch\s+(?:the\s+)?(?:page|url|website)|website|webpage|online)\b",
        re.IGNORECASE)),
)
_AGENT_CATEGORY_RULES = (
    ("git", re.compile(
        r"\b(?:git|branch(?:es)?|commits?|committed|staged?|unstage|diff|push|pull|"
        r"merge|stash|tags?|remotes?|fetch|blame)\b", re.IGNORECASE)),
    ("command", re.compile(
        r"\b(?:run|execute|commands?|shell|terminal|scripts?|tests?|pytest|unittest|"
        r"suite|start|stop|process(?:es)?|background|server|logs?)\b", re.IGNORECASE)),
    ("system", re.compile(
        r"\b(?:system|os|operating|cpu|memory|ram|disk|storage|environment|env|"
        r"variables?|which|executable|version)\b", re.IGNORECASE)),
    ("web", re.compile(
        r"https?://|\b(?:web|online|internet|urls?|http|download|fetch|page|"
        r"website|browse|api|request)\b", re.IGNORECASE)),
    ("project", re.compile(
        r"\b(?:project|repo|repository|codebase|source|overview|stats|todos?|"
        r"fixme|readme|code|python|syntax)\b", re.IGNORECASE)),
    ("file", re.compile(
        r"\b(?:files?|folders?|director(?:y|ies)|paths?|tree|read|write|edit|"
        r"replace|checksum|hash|metadata|move|rename|copy|remove|delete|grep|find|"
        r"search)\b|\.[a-z0-9]{1,8}\b", re.IGNORECASE)),
)
_INTENT_RULES = (
    ("create", re.compile(
        r"\b(?:add|create|make|new|save|remember|record|store|write|jot|log|"
        r"schedule|book|set up)\b", re.IGNORECASE)),
    ("delete", re.compile(
        r"\b(?:delete|remove|forget|trash|drop|cancel|clear)\b", re.IGNORECASE)),
    ("update", re.compile(
        r"\b(?:update|edit|change|modify|rename|reschedule|move|mark|complete|"
        r"finish|pin|unpin|archive|restore|set)\b", re.IGNORECASE)),
    ("run", re.compile(
        r"\b(?:run|execute|start|stop|tests?|compile|build)\b", re.IGNORECASE)),
    ("read", re.compile(
        r"\b(?:show|list|read|find|search|look up|view|open|display|what|which|"
        r"where|get|recent|history|summarize)\b", re.IGNORECASE)),
)
_READ_ONLY_PREFIXES = (
    "read_", "list_", "search_", "find_", "get_", "checksum_",
)
_READ_ONLY_AGENT_TOOLS = {
    "tree", "diff_files", "git_status", "git_diff", "git_log", "git_show",
    "git_blame", "git_remote", "process_status", "process_list", "system_info",
    "disk_usage", "environment_info", "which_command", "project_overview",
    "find_todos", "code_stats", "python_check", "web_search", "fetch_webpage",
    "http_request",
}
_UPDATE_AGENT_TOOLS = {
    "write_file", "edit_file", "move_file", "copy_file",
    "git_branch", "git_stage", "git_unstage", "git_commit", "git_restore",
    "git_stash", "git_fetch", "git_pull", "git_push", "git_tag", "git_merge",
}
_DELETE_AGENT_TOOLS = {"delete_file", "delete_directory", "stop_process"}
_RUN_AGENT_TOOLS = {
    "run_command", "run_tests", "start_process", "python_check",
}


def _request_intents(request, context):
    text = " ".join([_strip_title_clauses(request)] + [_strip_title_clauses(line) for line in _context_lines(context)])
    return tuple(name for name, pattern in _INTENT_RULES if pattern.search(text))


def _tool_intents(name):
    if name in _READ_ONLY_AGENT_TOOLS or name.startswith(_READ_ONLY_PREFIXES):
        return {"read"}
    if name in _DELETE_AGENT_TOOLS or name.startswith("delete_"):
        return {"delete"}
    if name in _RUN_AGENT_TOOLS:
        return {"run"}
    if name in _UPDATE_AGENT_TOOLS or name.startswith((
        "update_", "edit_", "archive_", "restore_"
    )):
        if name in {"write_file", "copy_file"}:
            return {"update", "create"}
        return {"update"}
    if name.startswith(("create_", "save_", "start_")):
        return {"create"}
    if name.startswith("copy_"):
        return {"create"}
    if name.startswith("move_"):
        return {"update"}
    if name.startswith("download_"):
        return {"create", "read"}
    return {"create", "update", "delete", "read", "run"}


_WEB_LIBRARY_TOOLS = {
    "search_library", "list_documents", "read_document", "read_notes", "read_note",
    "read_calendar_events", "read_tasks", "read_projects", "read_memories",
    "read_memory", "read_reports", "read_experiences", "read_learning_history",
}
_AGENT_FILE_TOOLS = {
    "list_directory", "tree", "read_file", "read_files", "write_file", "edit_file",
    "search_files", "find_files", "get_file_info", "checksum_file",
    "create_directory", "move_file", "copy_file", "delete_file",
    "delete_directory", "diff_files", "undo_change",
}
_AGENT_CATEGORY_TOOLS = {
    "command": {
        "run_command", "start_process", "process_status", "process_list",
        "stop_process", "run_tests",
    },
    "system": {"system_info", "disk_usage", "environment_info", "which_command"},
    "web": {"web_search", "fetch_webpage", "http_request", "download_file"},
    "project": {
        "project_overview", "find_todos", "code_stats", "python_check",
        "run_tests", "search_files", "list_directory", "tree",
    },
}


def _strip_title_clauses(text):
    return _TITLE_CLAUSE.sub(" ", text or "")


def _web_category_map(registry):
    mapping = {}
    for name in registry.names():
        if "calendar_event" in name:
            mapping.setdefault("calendar", set()).add(name)
        if "_task" in name:
            mapping.setdefault("task", set()).add(name)
        if "_project" in name:
            mapping.setdefault("project", set()).add(name)
        if "_note" in name:
            mapping.setdefault("note", set()).add(name)
        if "document" in name:
            mapping.setdefault("document", set()).add(name)
        if name in _WEB_LIBRARY_TOOLS:
            mapping.setdefault("library", set()).add(name)
        if "_memor" in name:
            mapping.setdefault("memory", set()).add(name)
        if "_report" in name:
            mapping.setdefault("report", set()).add(name)
        if name in {"read_settings", "update_settings"}:
            mapping.setdefault("settings", set()).add(name)
        if "_experience" in name or name == "read_learning_history":
            mapping.setdefault("evolution", set()).add(name)
        if name in {"web_search", "fetch_webpage"}:
            mapping.setdefault("web", set()).add(name)
    return mapping


def _agent_category_map(registry):
    mapping = {"file": set(registry.names())}
    for category, names in _AGENT_CATEGORY_TOOLS.items():
        selected = set(registry.names()) & names
        if selected:
            mapping[category] = selected
    git_tools = {name for name in registry.names() if name.startswith("git_")}
    if git_tools:
        mapping["git"] = git_tools
    mapping["file"] = set(registry.names()) & _AGENT_FILE_TOOLS
    return mapping


def _candidate_categories(registry, request, context):
    if registry.name == "web":
        rules = _WEB_CATEGORY_RULES
    elif registry.name == "agent":
        rules = _AGENT_CATEGORY_RULES
    else:
        return ()
    text = " ".join(
        [_strip_title_clauses(request)]
        + [_strip_title_clauses(line) for line in _context_lines(context)]
    )
    if not text.strip():
        return ()
    return tuple(category for category, pattern in rules if pattern.search(text))


def _candidate_registry(registry, request, context):
    categories = _candidate_categories(registry, request, context)
    if not categories:
        return registry
    intents = _request_intents(request, context)
    raw_text = " ".join([_strip_title_clauses(request)] + _context_lines(context))
    url_only = bool(
        registry.name == "web" and "web" in categories
        and re.search(r"https?://\S+|www\.\S+", raw_text, re.IGNORECASE)
        and not re.search(r"\b(?:search|google|look up)\b", raw_text, re.IGNORECASE)
    )
    library_search = bool(
        registry.name == "web" and re.search(
            r"\b(?:search|find|look up)\b[^.!?\n]{0,60}"
            r"\b(?:library|workspace|documents?|notes?|everything)\b"
            r"|\b(?:library|workspace)\b[^.!?\n]{0,40}\b(?:search|find)\b",
            raw_text, re.IGNORECASE,
        )
    )
    key = (registry.cache_key(), categories, intents, url_only, library_search)
    with _caches_lock:
        cached = _candidate_cache.get(key)
        if cached is not None:
            _candidate_cache.move_to_end(key)
            return cached
    mapping = (
        _web_category_map(registry) if registry.name == "web"
        else _agent_category_map(registry) if registry.name == "agent"
        else {}
    )
    names = set()
    for category in categories:
        names.update(mapping.get(category, ()))
    if url_only and registry.get("fetch_webpage") is not None:
        names = {"fetch_webpage"}
    elif library_search and registry.get("search_library") is not None:
        names = {"search_library"}
    elif intents:
        narrowed = {
            name for name in names
            if _tool_intents(name) & set(intents)
        }
        if narrowed:
            names = narrowed
    if not names or len(names) >= len(registry):
        return registry
    filtered = ToolRegistry(
        registry.name,
        [spec for spec in registry.specs() if spec.name in names],
    )
    with _caches_lock:
        _candidate_cache[key] = filtered
        _candidate_cache.move_to_end(key)
        while len(_candidate_cache) > CANDIDATE_CACHE_SIZE:
            _candidate_cache.popitem(last=False)
    _count("filtered_registries")
    return filtered


def _registry_prompt(registry):
    if registry._prompt_cache is not None:
        return registry._prompt_cache
    lines = []
    for spec in registry.specs():
        arguments = []
        for name, kind in spec.properties:
            short_kind = {
                "integer": ":int", "number": ":num", "boolean": ":bool",
                "array": ":list", "object": ":obj",
            }.get(str(kind), "")
            suffix = "" if name in spec.required else "?"
            arguments.append(f"{name}{suffix}{short_kind}")
        lines.append(f"{spec.name}({', '.join(arguments)}): {spec.summary}")
    registry._prompt_cache = "\n".join(lines)
    return registry._prompt_cache


def _router_messages(registry, request, context, today):
    system = (
        'Return only compact JSON: {"tools":[{"name":"...","arguments":{},'
        '"depends_on":[]}],"clarify":""}\n'
        "Rules: only listed tools; compact args; no prose; never invent ids/paths/values; "
        "use title/target/query; for update/edit use target for the existing item and "
        "title only for a new title; omit unneeded or empty args; remember/save->save, "
        "forget/delete->delete, show/list/read->read; max "
        f"{MAX_ROUTED_TOOLS} calls; depends_on=[earlier 0-based]; "
        "missing/ambiguous->clarify and no tools; no tool->empty tools and clarify.\n"
        "Tools:\n" + _registry_prompt(registry)
    )
    user_payload = {"request": _trim_text(request, 1200)}
    if today:
        user_payload["now"] = today
    lines = _context_lines(context)
    if lines:
        user_payload["context"] = lines
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False, separators=(",", ":"))},
    ]


def _complete_router(base_url, messages, timeout):
    schema = getattr(_call_context, "schema", None)
    payload = {
        "model": TOOL_ROUTER_MODEL_ID,
        "messages": messages,
        "stream": False,
        "format": schema or "json",
        "keep_alive": ROUTER_KEEP_ALIVE,
        "think": False,
        "options": {
            "temperature": 0,
            "num_ctx": ROUTER_NUM_CTX,
            "num_predict": ROUTER_MAX_TOKENS,
        },
    }
    url = f"{ollama.normalize_base_url(base_url)}/api/chat"
    headers = {"Content-Type": "application/json", "Accept": "application/json"}

    def post(body):
        request = urlrequest.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urlrequest.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))

    try:
        try:
            data = post(payload)
        except HTTPError as error:
            try:
                detail = error.read().decode("utf-8", "replace")
            except OSError:
                detail = ""
            # Some models reject the 'think' field. Retry once without it so a
            # router model still works when reasoning cannot be turned off.
            lowered = detail.casefold()
            if "think" in lowered and "support" in lowered:
                fallback = {key: value for key, value in payload.items() if key != "think"}
                data = post(fallback)
            else:
                try:
                    message = json.loads(detail).get("error", "")
                except ValueError:
                    message = detail
                raise ollama.OllamaError(ollama._friendly_error(
                    message or f"Ollama HTTP {error.code}.", TOOL_ROUTER_MODEL_ID
                )) from error
    except HTTPError as error:
        try:
            detail = json.loads(error.read().decode("utf-8", "replace")).get("error", "")
        except (ValueError, OSError):
            detail = ""
        raise ollama.OllamaError(ollama._friendly_error(detail or f"Ollama HTTP {error.code}.", TOOL_ROUTER_MODEL_ID)) from error
    except (URLError, TimeoutError, OSError) as error:
        raise ollama.OllamaError("Could not reach the tool router.") from error
    except ValueError as error:
        raise ollama.OllamaError("The tool router returned an invalid response.") from error
    if data.get("error"):
        raise ollama.OllamaError(ollama._friendly_error(str(data["error"]), TOOL_ROUTER_MODEL_ID))
    message = data.get("message") or {}
    content = str(message.get("content") or "")
    return _RouterReply(content, {
        key: data.get(key)
        for key in (
            "load_duration", "prompt_eval_duration", "eval_duration",
            "total_duration", "prompt_eval_count", "eval_count",
        )
    })


def _extract_json(text):
    """Parse JSON, then recover the first JSON object from stray text."""
    candidate = (text or "").strip()
    if candidate.startswith("```"):
        lines = candidate.splitlines()
        if len(lines) >= 3 and lines[-1].strip() == "```":
            candidate = "\n".join(lines[1:-1]).strip()
    try:
        payload = json.loads(candidate)
    except (TypeError, ValueError):
        payload = None
    if isinstance(payload, dict):
        return payload
    if not candidate:
        return None
    decoder = json.JSONDecoder()
    for position, character in enumerate(candidate):
        if character != "{":
            continue
        try:
            item, _ = decoder.raw_decode(candidate, position)
        except ValueError:
            continue
        if isinstance(item, dict):
            return item
    return None


def _type_matches(value, expected):
    if expected in (None, "", "any"):
        return True
    if isinstance(expected, (list, tuple)):
        return any(_type_matches(value, item) for item in expected)
    if expected == "string":
        return isinstance(value, str)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "array":
        return isinstance(value, list)
    if expected == "object":
        return isinstance(value, dict)
    return True


def _canonical_arguments(arguments):
    return json.dumps(arguments, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _number_grounded(value, text):
    token = str(value)
    if not token:
        return False
    return re.search(rf"(?<!\d){re.escape(token)}(?!\d)", text or "") is not None


def _path_grounded(value, text):
    candidate = str(value or "").strip()
    if candidate in ("", ".", "./"):
        return True
    lowered = candidate.casefold()
    return lowered in (text or "").casefold()


_DATE_TIME_KEYS = {
    "date", "start_time", "end_time", "due_date", "due_time", "deadline",
}
_DATE_TIME_HINT = re.compile(
    r"\b(?:today|tomorrow|yesterday|tonight|next|this|monday|tuesday|wednesday|"
    r"thursday|friday|saturday|sunday|january|february|march|april|may|june|july|"
    r"august|september|october|november|december|at|am|pm|noon|midnight|date|time|"
    r"due|deadline|schedule|appointment|meeting|event|remind|calendar|week|month|"
    r"[0-9])\b",
    re.IGNORECASE,
)
_BOOL_KEY_WORDS = {
    "permanent": ("permanent", "permanently", "forever"),
    "archived": ("archive", "archived", "archives"),
    "include_archived": ("archive", "archived"),
    "include_inactive": ("inactive", "archived"),
    "active": ("active", "activate", "reactivate", "enable"),
    "approved": ("approve", "approved", "approval"),
    "pinned": ("pin", "pinned", "unpin"),
    "recursive": ("recursive", "recursively", "all"),
    "force": ("force", "forced"),
    "overwrite": ("overwrite", "replace"),
    "missing_ok": ("ignore", "missing"),
    "all": ("all", "everything", "every"),
    "staged": ("staged", "staging"),
    "no_ff": ("no-ff", "no ff"),
    "set_upstream": ("upstream",),
    "reveal": ("reveal", "show value", "print value"),
}
_STOP_WORDS = {
    "the", "and", "for", "that", "this", "with", "from", "into", "about",
    "your", "you", "are", "was", "were", "will", "have", "has", "had",
    "not", "can", "could", "would", "should", "please", "called",
    "titled", "named", "user", "users", "some", "any", "all", "one",
}


def _value_grounded(key, value, text, strict=False):
    if key in _DATE_TIME_KEYS:
        return True
    lowered_text = (text or "").casefold()
    words = set(re.findall(r"[a-z0-9]{2,}", lowered_text))
    if isinstance(value, bool):
        candidates = _BOOL_KEY_WORDS.get(key, (key.replace("_", " "),))
        return any(
            re.search(
                rf"(?<![a-z0-9]){re.escape(phrase)}(?![a-z0-9])", lowered_text
            ) is not None
            for phrase in candidates
        )
    if isinstance(value, (int, float)):
        return _number_grounded(value, text)
    if isinstance(value, str):
        candidate = value.strip().casefold()
        if not candidate:
            return False
        if candidate in lowered_text:
            return True
        tokens = [
            token for token in re.findall(r"[a-z0-9]{2,}", candidate)
            if token not in _STOP_WORDS
        ]
        if not tokens:
            return False
        matches = sum(
            1 for token in tokens
            if token in words or (
                len(token) >= 4 and any(token in word or word in token for word in words)
            )
        )
        if strict:
            return matches == len(tokens)
        return matches >= max(1, (len(tokens) + 1) // 2)
    if isinstance(value, list):
        return bool(value) and all(_value_grounded(key, item, text) for item in value)
    if isinstance(value, dict):
        return bool(value)
    return False


def _validate_calls(registry, raw_calls, grounding_text=""):
    """Return (calls, status, reason). Status is ok, clarify, or invalid."""
    if not isinstance(raw_calls, list):
        return (), "invalid", "tools must be a list"
    if len(raw_calls) > MAX_ROUTED_TOOLS:
        return (), "invalid", "too many tool calls"

    deduped = []
    index_map = {}
    signature_indexes = {}
    for old_index, raw in enumerate(raw_calls):
        if not isinstance(raw, dict):
            return (), "invalid", "tool call must be an object"
        name = raw.get("name")
        if not isinstance(name, str) or not name.strip():
            return (), "invalid", "tool name is missing"
        name = name.strip()
        spec = registry.get(name)
        if spec is None:
            return (), "invalid", f"tool is not available: {name}"
        arguments = raw.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            return (), "invalid", "arguments must be an object"
        arguments = dict(arguments)
        depends = raw.get("depends_on") or []
        if not isinstance(depends, list) or any(
            not isinstance(item, int) or isinstance(item, bool) or item < 0 or item >= old_index
            for item in depends
        ):
            return (), "invalid", "depends_on must list earlier call indexes"

        known = {key: kind for key, kind in spec.properties}
        # A small router can guess a record id or a path that the user never
        # mentioned, and often fills unused optional fields with empty strings
        # or invented default values. Drop ungrounded optional arguments.
        dropped_id = False
        for key in list(arguments):
            value = arguments[key]
            if key not in known:
                if value is None or value == "" or (
                    isinstance(value, (list, dict)) and not value
                ):
                    arguments.pop(key)
                continue
            if key in spec.required:
                continue
            if value is None or value == "" or (
                isinstance(value, (list, dict)) and not value
            ):
                arguments.pop(key)
                continue
            if key == "end_time" and value == arguments.get("start_time"):
                arguments.pop(key)
                continue
            if key in _DATE_TIME_KEYS and not _DATE_TIME_HINT.search(grounding_text or ""):
                arguments.pop(key)
                continue
            if key in {"notes", "description"} and isinstance(value, str) and value.strip().casefold() in {
                "complete", "completed", "done", "pending", "in_progress",
                "cancelled", "canceled", "active", "open",
            }:
                arguments.pop(key)
                continue
            if key == "id" or key.endswith("_id"):
                if isinstance(value, bool) or not isinstance(value, (int, str)):
                    continue
                if not _number_grounded(value, grounding_text):
                    arguments.pop(key)
                    dropped_id = dropped_id or key == "id"
                continue
            if key in {"path", "cwd"} and isinstance(value, str):
                if not _path_grounded(value, grounding_text):
                    arguments.pop(key)
                continue
            if not _value_grounded(key, value, grounding_text, strict=True):
                arguments.pop(key)
        if name.startswith(("update_", "edit_")) and "title" in arguments:
            has_selector = any(
                key in arguments for key in ("id", "target", "query", "name")
            )
            rename = re.search(
                r"\b(?:rename|retitle|new\s+title|title\s+(?:to|as)|call\s+it)\b",
                grounding_text or "", re.IGNORECASE,
            )
            if not rename:
                if not has_selector and "target" in known:
                    arguments["target"] = arguments.pop("title")
                elif not has_selector and "query" in known:
                    arguments["query"] = arguments.pop("title")
                else:
                    arguments.pop("title")
        if isinstance(arguments.get("title"), str):
            title = arguments["title"].strip()
            for other_key in ("content", "description", "notes", "body"):
                suffix = arguments.get(other_key)
                if not isinstance(suffix, str) or not suffix.strip():
                    continue
                if title.casefold().endswith(suffix.strip().casefold()):
                    prefix = title[:-len(suffix.strip())].rstrip(" -:,")
                    prefix = re.sub(
                        r"\b(?:with|and)\s+(?:content|description|notes?|body)\s*$",
                        "", prefix, flags=re.IGNORECASE,
                    ).strip(" -:,")
                    if prefix:
                        title = prefix
            arguments["title"] = title
        if dropped_id and not any(
            key in arguments for key in ("target", "query", "title", "name")
        ):
            return (), "invalid", "invented id"
        for key in list(arguments):
            if key not in known:
                continue
            kind = known[key]
            value = arguments[key]
            # Accept common small-model variants, then run strict validation.
            if kind == "array" and isinstance(value, str) and value.strip():
                arguments[key] = [value.strip()]
            elif kind == "integer" and isinstance(value, str) and re.fullmatch(
                r"-?\d+", value.strip()
            ):
                arguments[key] = int(value.strip())
            elif kind == "number" and isinstance(value, str) and re.fullmatch(
                r"-?\d+(?:\.\d+)?", value.strip()
            ):
                arguments[key] = float(value.strip())
        for key in spec.required:
            value = arguments.get(key)
            if value is None or isinstance(value, bool):
                continue
            if key in _DATE_TIME_KEYS or key == "id" or key.endswith("_id"):
                continue
            if not _value_grounded(key, value, grounding_text):
                if key in {"content", "query", "command", "url"} or re.search(
                    r"\d", str(value)
                ):
                    return (), "invalid", f"ungrounded argument: {key}"
        selector_props = {"id", "target", "query", "title", "name"} & set(known)
        if (
            spec.mutating and selector_props
            and not name.startswith(("create_", "save_"))
            and not any(key in arguments for key in selector_props)
        ):
            return (), "invalid", "missing reference"
        for key, value in arguments.items():
            if key not in known:
                return (), "invalid", f"unknown argument: {key}"
            if not _type_matches(value, known[key]):
                return (), "invalid", f"wrong type for argument: {key}"
        for required in spec.required:
            if required not in arguments and arguments.get(required) is None:
                return (), "clarify", required

        signature = (name, _canonical_arguments(arguments))
        if signature in signature_indexes:
            index_map[old_index] = signature_indexes[signature]
            continue
        mapping = [index_map[index] for index in depends if index in index_map]
        new_index = len(deduped)
        index_map[old_index] = new_index
        signature_indexes[signature] = new_index
        deduped.append((signature, {
            "name": name,
            "arguments": arguments,
            "depends_on": tuple(dict.fromkeys(mapping)),
        }))

    calls = tuple(item[1] for item in deduped)
    return calls, "ok", ""


def _plan_from_payload(registry, payload, grounding_text=""):
    if not isinstance(payload, dict):
        return RoutePlan("fallback", reason="route output is not an object")
    clarify = payload.get("clarify")
    if clarify is not None and not isinstance(clarify, str):
        return RoutePlan("fallback", reason="clarify must be a string")
    clarify = (clarify or "").strip()
    if len(clarify) > 300:
        return RoutePlan("fallback", reason="clarify question is too long")
    if clarify:
        _count("clarify")
        return RoutePlan("clarify", clarify=clarify)
    raw_calls = payload.get("tools")
    if raw_calls is None:
        if isinstance(payload.get("name"), str) and isinstance(payload.get("arguments"), dict):
            # Some small-model responses omit the envelope and return one call.
            raw_calls = [{"name": payload["name"], "arguments": payload["arguments"]}]
        else:
            raw_calls = []
    calls, status, reason = _validate_calls(registry, raw_calls, grounding_text)
    if status == "invalid":
        _count("invalid_plans")
        return RoutePlan("fallback", reason=reason)
    if status == "clarify":
        field = reason
        tool = "the tool"
        if raw_calls and isinstance(raw_calls[0], dict) and isinstance(raw_calls[0].get("name"), str):
            tool = raw_calls[0]["name"]
        question = f"What detail should I use for {field} in {tool}?"
        _count("clarify")
        return RoutePlan("clarify", clarify=question, reason=f"missing argument: {field}")
    if not calls:
        _count("no_tool_plans")
        return RoutePlan("none")
    _count("plans")
    return RoutePlan("plan", calls=calls)


def _cache_key(registry, request, context, today):
    context_text = "\n".join(_context_lines(context))
    return (
        registry.signature(),
        " ".join((request or "").split()).casefold(),
        context_text,
        str(today or date_stamp())[:10],
    )


def date_stamp(now=None):
    return (now or datetime.now()).strftime("%Y-%m-%d %H:%M")


def route(base_url, request, registry, *, context=None, today=None, use_cache=True, timeout=None):
    """Ask the router model for a validated tool plan.

    ``status`` is ``plan`` (execute calls), ``none`` (no tool needed),
    ``clarify`` (ask ``clarify`` and execute nothing), or ``fallback`` (use
    the existing main-model tool path).
    """
    if not len(registry):
        return RoutePlan("none")
    today = today or date_stamp()
    key = _cache_key(registry, request, context, today)
    if use_cache:
        with _caches_lock:
            cached = _route_cache.get(key)
            if cached and time.monotonic() - cached[0] < ROUTE_CACHE_SECONDS:
                _route_cache.move_to_end(key)
                _count("cache_hits")
                plan = RoutePlan(**{**cached[1].__dict__, "cached": True})
                return plan
    owner = True
    inflight = None
    if use_cache:
        with _caches_lock:
            inflight = _inflight_requests.get(key)
            if inflight is not None:
                owner = False
            else:
                inflight = _Inflight()
                _inflight_requests[key] = inflight
    if not owner:
        _count("coalesced_requests")
        if inflight.event.wait(ROUTER_TIMEOUT_SECONDS * 2 + 5) and inflight.plan is not None:
            return RoutePlan(**{**inflight.plan.__dict__, "cached": True})
        _count("fallbacks")
        return RoutePlan("fallback", reason="shared route request failed")

    plan = None
    try:
        # Only tools relevant to this request are shown to the router; when no
        # domain is clear, the full environment registry is used unchanged.
        candidate = _candidate_registry(registry, request, context)
        grounding_text = " ".join([request or ""] + _context_lines(context))
        messages = _router_messages(candidate, request, context, today)
        timeout = timeout or ROUTER_TIMEOUT_SECONDS
        started = time.perf_counter()
        _count("invocations")
        payload = None
        last_reason = ""
        schema = _router_schema(candidate)
        for attempt in range(2):
            _call_context.schema = schema
            try:
                content = _complete_router(base_url, messages, timeout)
            except ollama.OllamaError as error:
                last_reason = str(error)
                _count("failures")
                break
            finally:
                _call_context.schema = None
            _record_model_meta(getattr(content, "meta", None))
            if not str(content).strip():
                last_reason = "empty response"
                _count("empty_router_responses")
                break
            payload = _extract_json(content)
            if isinstance(payload, dict):
                break
            last_reason = "invalid JSON"
            _count("invalid_json")
            if attempt == 0:
                # Controlled recovery: one reminder, with the invalid output removed.
                messages = messages + [
                    {"role": "assistant", "content": _trim_text(content, 400)},
                    {"role": "user", "content": "Return only one valid JSON object matching the schema."},
                ]
        elapsed_ms = (time.perf_counter() - started) * 1000
        _record_latency(elapsed_ms)
        if not isinstance(payload, dict):
            _count("fallbacks")
            plan = RoutePlan(
                "fallback", reason=last_reason or "invalid JSON",
                router_ms=round(elapsed_ms, 2),
            )
            return plan
        plan = _plan_from_payload(candidate, payload, grounding_text)
        plan.router_ms = round(elapsed_ms, 2)
        if plan.status == "fallback":
            _count("fallbacks")
        elif use_cache:
            with _caches_lock:
                _route_cache[key] = (time.monotonic(), plan)
                _route_cache.move_to_end(key)
                while len(_route_cache) > ROUTE_CACHE_SIZE:
                    _route_cache.popitem(last=False)
        return plan
    finally:
        if inflight is not None:
            with _caches_lock:
                if _inflight_requests.get(key) is inflight:
                    _inflight_requests.pop(key, None)
            inflight.plan = plan or RoutePlan("fallback", reason="route failed")
            inflight.event.set()


# ---------------------------------------------------------------------------
# Execution pipeline
# ---------------------------------------------------------------------------

def _call_key(name, arguments):
    return (name, _canonical_arguments(arguments))


def _recent_mutation(registry, key, now):
    cache_key = (registry.name, key)
    with _caches_lock:
        entry = _recent_mutations.get(cache_key)
        if entry and now - entry[0] < DUPLICATE_MUTATION_SECONDS:
            return entry[1]
        if entry:
            _recent_mutations.pop(cache_key, None)
    return None


def _store_recent_mutation(registry, key, result, now):
    with _caches_lock:
        cache_key = (registry.name, key)
        _recent_mutations[cache_key] = (now, result)
        _recent_mutations.move_to_end(cache_key)
        while len(_recent_mutations) > ROUTE_CACHE_SIZE:
            _recent_mutations.popitem(last=False)


def tool_result_succeeded(result):
    """Interpret the explicit outcome fields shared by workspace tools."""
    if isinstance(result, dict):
        # A result is a failure when it explicitly says so. An empty error
        # string (or None) is treated as "no error" so successful results that
        # include the key with a null value are not misclassified.
        error = result.get("error", _MISSING)
        if error is not _MISSING and error not in (None, False, ""):
            return False
        if result.get("ok") is False or result.get("success") is False:
            return False
        if result.get("requires_user_approval") or result.get("outcome_unknown"):
            return False
        exit_code = result.get("exit_code")
        if isinstance(exit_code, (int, float)) and not isinstance(exit_code, bool) and exit_code != 0:
            return False
        return True
    text = str(result or "").strip()
    if not text:
        return False
    lowered = text.casefold()
    return not (
        lowered.startswith(("tool error", "command not run", "cancelled", "error:"))
        or "denied by the user" in lowered
        or "cancelled by the user" in lowered
    )


def _default_success(result):
    return tool_result_succeeded(result)


def execute_plan(
    registry,
    plan,
    executor,
    *,
    success_check=None,
    before_execute=None,
    timeout=None,
):
    """Execute a validated plan with duplicate protection and safe parallelism.

    Independent read-only calls run in parallel. Mutations and dependent calls
    stay in order. Each result has ``name``, ``arguments``, ``success``,
    ``result``, ``duplicate`` and ``skipped``. A dependent call is skipped when
    an earlier call it depends on did not succeed. A read-only tool retries once
    only when execution raises. A successful mutation with the same arguments is
    not executed twice in a short window.
    """
    success_check = success_check or _default_success
    now = time.monotonic()
    results = []
    if plan.status != "plan":
        return results
    calls = list(plan.calls)

    def run_attempts(index, name, arguments, spec, notify=True):
        if notify and callable(before_execute):
            before_execute(index, name, arguments)
        _count("executions")
        attempts = 2 if spec.read_only and not spec.mutating else 1
        result = None
        success = False
        for attempt in range(attempts):
            try:
                result = executor(name, arguments)
                success = bool(success_check(result))
                # A reported read-only failure is a real answer; only an
                # exception gets the one retry for a temporary error.
                break
            except TimeoutError:
                result = {
                    "error": "The tool timed out.",
                    "outcome_unknown": True,
                }
                success = False
                if attempt + 1 >= attempts:
                    break
            except Exception as error:
                result = {"error": str(error)}
                success = False
                if attempt + 1 >= attempts:
                    break
        if success:
            _count("successful_executions")
        else:
            _count("failed_executions")
        return success, result

    index = 0
    while index < len(calls):
        call = calls[index]
        name = call["name"]
        arguments = call["arguments"]
        spec = registry.get(name)
        if spec is None:
            results.append({
                "name": name, "arguments": arguments, "success": False,
                "result": {"error": "Tool is not available."}, "duplicate": False, "skipped": True,
            })
            index += 1
            continue
        failed_dependency = [
            dependency for dependency in call.get("depends_on", ())
            if dependency >= index or dependency >= len(results)
            or not results[dependency]["success"]
        ]
        if failed_dependency:
            results.append({
                "name": name, "arguments": arguments, "success": False,
                "result": {"error": "Skipped because an earlier tool call failed."},
                "duplicate": False, "skipped": True,
            })
            index += 1
            continue
        key = _call_key(name, arguments)
        if spec.mutating:
            prior = _recent_mutation(registry, key, now)
            if prior is not None:
                _count("duplicate_mutations_blocked")
                results.append({
                    "name": name, "arguments": arguments, "success": True,
                    "result": prior, "duplicate": True, "skipped": False,
                })
                index += 1
                continue
            success, result = run_attempts(index, name, arguments, spec)
            if success:
                _store_recent_mutation(registry, key, result, now)
            results.append({
                "name": name, "arguments": arguments, "success": success,
                "result": result, "duplicate": False, "skipped": False,
            })
            index += 1
            continue

        if not spec.read_only:
            success, result = run_attempts(index, name, arguments, spec)
            results.append({
                "name": name, "arguments": arguments, "success": success,
                "result": result, "duplicate": False, "skipped": False,
            })
            index += 1
            continue

        # Collect independent read-only calls that are ready now. A later call
        # that depends on a call in this batch waits for the next pass.
        batch = [index]
        next_index = index + 1
        while next_index < len(calls):
            next_call = calls[next_index]
            next_spec = registry.get(next_call["name"])
            if next_spec is None or not next_spec.read_only or next_spec.mutating:
                break
            next_deps = next_call.get("depends_on", ())
            if any(dep >= index for dep in next_deps):
                break
            if any(
                dep >= len(results) or not results[dep]["success"]
                for dep in next_deps
            ):
                break
            batch.append(next_index)
            next_index += 1

        if len(batch) == 1:
            success, result = run_attempts(index, name, arguments, spec)
            results.append({
                "name": name, "arguments": arguments, "success": success,
                "result": result, "duplicate": False, "skipped": False,
            })
            index += 1
            continue

        if callable(before_execute):
            for batch_index in batch:
                batch_call = calls[batch_index]
                before_execute(
                    batch_index, batch_call["name"], batch_call["arguments"]
                )
        workers = min(4, len(batch))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            outcomes = dict(pool.map(
                lambda batch_index: (
                    batch_index,
                    run_attempts(
                        batch_index, calls[batch_index]["name"],
                        calls[batch_index]["arguments"],
                        registry.get(calls[batch_index]["name"]),
                        notify=False,
                    ),
                ),
                batch,
            ))
        for batch_index in batch:
            batch_call = calls[batch_index]
            success, result = outcomes[batch_index]
            results.append({
                "name": batch_call["name"], "arguments": batch_call["arguments"],
                "success": success, "result": result,
                "duplicate": False, "skipped": False,
            })
        index = batch[-1] + 1
    return results
