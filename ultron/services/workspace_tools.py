"""Validated, application-scoped tools exposed to the local assistant."""

import json
import logging
import os
import re
import sqlite3
import subprocess
import tempfile
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from ..constants import MEMORY_CATEGORIES, NOTE_COLORS
from ..helpers import now_str
from . import web_search
from .memory import relevant_memories, save_memory as save_memory_entry
from .workspace_search import search_workspace as search_app_workspace

MAX_TOOL_CALLS = 8
MAX_TOOL_RESULT_LENGTH = 12000
MAX_WORKSPACE_FILES_SCANNED = 120
MAX_WORKSPACE_FILE_BYTES = 256 * 1024
WORKSPACE_TEXT_EXTENSIONS = frozenset(
    {
        ".txt", ".md", ".mdx", ".rst", ".py", ".pyi", ".ipynb", ".html", ".htm", ".css",
        ".scss", ".sass", ".less", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".vue",
        ".svelte", ".json", ".jsonc", ".json5", ".sql", ".toml", ".yaml", ".yml", ".csv",
        ".xml", ".xsl", ".xslt", ".svg", ".sh", ".bash", ".zsh", ".fish",
        ".ini", ".cfg", ".conf", ".properties", ".env.example", ".go", ".rs", ".java",
        ".kt", ".kts", ".c", ".h", ".cc", ".cpp", ".hpp", ".cs", ".php", ".rb", ".swift",
        ".dart", ".gradle", ".mk", ".make", ".graphql", ".gql", ".proto", ".tex", ".lock",
    }
)
WORKSPACE_IGNORED_DIRECTORIES = frozenset(
    {".git", ".venv", "node_modules", "__pycache__", "instance", "build", "dist"}
)
DEFAULT_WORKSPACE_ROOT = Path(__file__).resolve().parents[2]

FILESYSTEM_TOOLS = frozenset({
    "search_workspace", "read_local_file", "create_local_file", "list_directory",
    "find_files", "search_files", "read_file", "write_file", "edit_file",
    "run_command", "git_status", "git_diff", "git_log", "git_show",
    "git_branch", "git_stage", "git_commit",
})
READ_ONLY_TOOLS = frozenset({
    "list_documents", "read_document", "read_tasks", "read_projects",
    "read_settings", "read_reports", "read_calendar_events", "read_memory",
    "read_memories", "read_notes", "read_note", "read_experiences",
    "read_learning_history", "search_library", "read_scheduled_tasks",
    "read_scheduled_task_runs", "search_workspace", "read_local_file",
    "list_directory", "find_files", "search_files", "read_file",
    "git_status", "git_diff", "git_log", "git_show", "web_search",
    "fetch_webpage",
})
SCHEDULED_TASK_TOOLS = (
    "read_scheduled_tasks", "read_scheduled_task_runs", "create_scheduled_task",
    "update_scheduled_task", "pause_scheduled_task", "resume_scheduled_task",
    "run_scheduled_task_now", "cancel_scheduled_task_run",
    "retry_scheduled_task_run", "delete_scheduled_task",
)
_MAX_SQLITE_ATTEMPTS = 2

logger = logging.getLogger(__name__)


class ToolError(ValueError):
    """A safe, user-presentable tool validation error."""


def _arguments(value, allowed, required=()):
    if not isinstance(value, dict):
        raise ToolError("Tool arguments must be a JSON object.")
    unknown = set(value) - set(allowed)
    missing = set(required) - set(value)
    if unknown:
        raise ToolError(f"Unsupported argument: {sorted(unknown)[0]}.")
    if missing:
        raise ToolError(f"Missing argument: {sorted(missing)[0]}.")
    return value


def _text(value, label, maximum, required=False):
    if not isinstance(value, str):
        raise ToolError(f"{label} must be text.")
    value = value.strip()
    if required and not value:
        raise ToolError(f"{label} is required.")
    if len(value) > maximum:
        raise ToolError(f"{label} is too long.")
    return value


def _content(value, maximum):
    if not isinstance(value, str):
        raise ToolError("Document content must be text.")
    if len(value) > maximum:
        raise ToolError("Document content is too long.")
    return value


def _date(value, label, optional=False):
    if optional and value in (None, ""):
        return None
    if not isinstance(value, str):
        raise ToolError(f"{label} could not be interpreted.")
    try:
        return datetime.strptime(value, "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError as error:
        raise ToolError(f"{label} could not be interpreted.") from error


def _time(value, label, fallback=None):
    if value in (None, ""):
        return fallback
    if not isinstance(value, str):
        raise ToolError(f"{label} must use HH:MM.")
    try:
        return datetime.strptime(value, "%H:%M").strftime("%H:%M")
    except ValueError as error:
        raise ToolError(f"{label} must use HH:MM.") from error


def _limit(args, key, default, maximum):
    value = args.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ToolError(f"{key.replace('_', ' ').title()} must be an integer.")
    return min(max(value, 1), maximum)


def _row_dict(row):
    return dict(row) if row is not None else None


def _search_workspace(db, arguments, workspace_root):
    args = _arguments(arguments, {"query"}, {"query"})
    query = _text(args["query"], "Query", 200, required=True)
    if len(query) < 2:
        raise ToolError("Search query must contain at least two characters.")
    rows = db.execute(
        """SELECT id, title, content, updated_at FROM documents
           WHERE title LIKE ? OR content LIKE ?
           ORDER BY updated_at DESC, id DESC LIMIT 6""",
        (f"%{query}%", f"%{query}%"),
    ).fetchall()
    results = {
        "documents": [
            {
                "id": row["id"],
                "title": row["title"],
                "excerpt": row["content"][:1200],
                "updated_at": row["updated_at"],
            }
            for row in rows
        ]
    }

    root = Path(workspace_root or DEFAULT_WORKSPACE_ROOT).resolve()
    needle = query.casefold()
    files = []
    scanned = 0
    try:
        for directory, child_dirs, file_names in os.walk(root, topdown=True, followlinks=False):
            current = Path(directory)
            child_dirs[:] = [
                name
                for name in child_dirs
                if name not in WORKSPACE_IGNORED_DIRECTORIES
                and not name.startswith(".")
                and not (current / name).is_symlink()
            ]
            for name in file_names:
                path = current / name
                if (
                    name.startswith(".")
                    or path.is_symlink()
                    or path.suffix.lower() not in WORKSPACE_TEXT_EXTENSIONS
                ):
                    continue
                scanned += 1
                if scanned > MAX_WORKSPACE_FILES_SCANNED:
                    break
                try:
                    if path.stat().st_size > MAX_WORKSPACE_FILE_BYTES:
                        continue
                    text = path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                position = text.casefold().find(needle)
                if position < 0:
                    continue
                start = max(0, position - 180)
                end = min(len(text), position + len(query) + 360)
                files.append({
                    "path": path.relative_to(root).as_posix(),
                    "excerpt": text[start:end],
                })
                if len(files) >= 5:
                    break
            if scanned > MAX_WORKSPACE_FILES_SCANNED or len(files) >= 5:
                break
    except OSError:
        pass
    results["files"] = files
    return results


def _read_document(db, arguments):
    args = _arguments(arguments, {"id", "title", "include_archived"})
    include_archived = args.get("include_archived", False)
    if not isinstance(include_archived, bool):
        raise ToolError("include_archived must be true or false.")
    if ("id" in args) == ("title" in args):
        raise ToolError("Provide exactly one of id or title.")
    if "id" in args:
        if isinstance(args["id"], bool) or not isinstance(args["id"], int):
            raise ToolError("Document id must be an integer.")
        row = db.execute("SELECT * FROM documents WHERE id = ?", (args["id"],)).fetchone()
    else:
        title = _text(args["title"], "Title", 200, required=True)
        rows = db.execute(
            "SELECT * FROM documents WHERE title = ? COLLATE NOCASE ORDER BY id DESC LIMIT 2",
            (title,),
        ).fetchall()
        if len(rows) > 1:
            raise ToolError("Several documents have that title. Search for the exact document before opening it.")
        row = rows[0] if rows else None
    if row is None or (row["archived"] and not include_archived):
        raise ToolError("Document not found.")
    return {"document": _row_dict(row)}


def _list_documents(db, arguments):
    args = _arguments(arguments, {"query", "limit", "include_archived"})
    query = _text(args.get("query", ""), "Search query", 200)
    limit = _limit(args, "limit", 20, 50)
    include_archived = args.get("include_archived", False)
    if not isinstance(include_archived, bool):
        raise ToolError("include_archived must be true or false.")
    rows = db.execute(
        "SELECT id,title,format,updated_at,substr(content,1,500) AS excerpt FROM documents "
        "WHERE (? OR archived=0) AND (title LIKE ? OR content LIKE ?) "
        "ORDER BY updated_at DESC LIMIT ?",
        (int(include_archived), f"%{query}%", f"%{query}%", limit),
    ).fetchall()
    return {"documents": [_row_dict(row) for row in rows]}


def _read_reports(db, arguments):
    args = _arguments(arguments, {"query", "limit", "include_archived"})
    query = _text(args.get("query", ""), "Search query", 200)
    limit = _limit(args, "limit", 10, 30)
    include_archived = args.get("include_archived", False)
    if not isinstance(include_archived, bool):
        raise ToolError("include_archived must be true or false.")
    rows = db.execute(
        "SELECT id,title,prompt,content,created_at,archived FROM research_reports "
        "WHERE (? OR archived=0) AND (title LIKE ? OR prompt LIKE ? OR content LIKE ?) "
        "ORDER BY created_at DESC,id DESC LIMIT ?",
        (int(include_archived), *(f"%{query}%",) * 3, limit),
    ).fetchall()
    return {"reports": [_row_dict(row) for row in rows]}


def _search_library(db, arguments):
    args = _arguments(arguments, {"query", "types", "limit"}, {"query"})
    query = _text(args["query"], "Search query", 200, required=True)
    types = args.get("types")
    if types is not None and (not isinstance(types, list) or any(item not in {"tasks", "projects", "documents", "notes", "folders", "conversations", "calendar", "memories", "research"} for item in types)):
        raise ToolError("Search types must be supported app sections.")
    limit = _limit(args, "limit", 20, 60)
    return search_app_workspace(db, query, types, limit)


def _create_report(db, arguments):
    args = _arguments(arguments, {"title", "prompt", "content"}, {"title", "prompt", "content"})
    title = _text(args["title"], "Report title", 240, required=True)
    prompt = _text(args["prompt"], "Research question", 20000, required=True)
    content = _content(args["content"], 500000)
    cur = db.execute("INSERT INTO research_reports(title,prompt,content,created_at) VALUES(?,?,?,?)", (title, prompt, content, now_str()))
    return {"report": _row_dict(db.execute("SELECT * FROM research_reports WHERE id=?", (cur.lastrowid,)).fetchone())}


def _update_report(db, arguments):
    args = _arguments(arguments, {"id", "title", "prompt", "content"}, {"id"})
    if isinstance(args["id"], bool) or not isinstance(args["id"], int): raise ToolError("Report id must be an integer.")
    row = db.execute("SELECT * FROM research_reports WHERE id=?", (args["id"],)).fetchone()
    if row is None: raise ToolError("Research report not found.")
    if not any(k in args for k in ("title", "prompt", "content")): raise ToolError("Provide a report field to update.")
    title = _text(args.get("title", row["title"]), "Report title", 240, required=True)
    prompt = _text(args.get("prompt", row["prompt"]), "Research question", 20000, required=True)
    content = _content(args.get("content", row["content"]), 500000)
    changed = any(
        value != row[column]
        for column, value in (("title", title), ("prompt", prompt), ("content", content))
    )
    website_html = "" if changed else row["website_html"]
    db.execute(
        "UPDATE research_reports SET title=?,prompt=?,content=?,website_html=? WHERE id=?",
        (title, prompt, content, website_html, args["id"]),
    )
    return {"report": _row_dict(db.execute("SELECT * FROM research_reports WHERE id=?", (args["id"],)).fetchone())}


def _delete_report(db, arguments):
    args = _arguments(arguments, {"id"}, {"id"})
    if isinstance(args["id"], bool) or not isinstance(args["id"], int): raise ToolError("Report id must be an integer.")
    row = db.execute("SELECT title FROM research_reports WHERE id=?", (args["id"],)).fetchone()
    if row is None: raise ToolError("Research report not found.")
    db.execute("DELETE FROM research_reports WHERE id=?", (args["id"],))
    return {"deleted": True, "id": args["id"], "title": row["title"]}


def _create_document(db, arguments):
    args = _arguments(arguments, {"title", "content"}, {"content"})
    title = _text(args.get("title", "Untitled document"), "Title", 200) or "Untitled document"
    content = _content(args["content"], 500000)
    timestamp = now_str()
    cursor = db.execute(
        "INSERT INTO documents (title, content, created_at, updated_at) VALUES (?, ?, ?, ?)",
        (title, content, timestamp, timestamp),
    )
    return {"document": _row_dict(db.execute("SELECT * FROM documents WHERE id = ?", (cursor.lastrowid,)).fetchone())}


def _edit_document(db, arguments):
    args = _arguments(arguments, {"id", "title", "content"}, {"id"})
    document_id = args["id"]
    if isinstance(document_id, bool) or not isinstance(document_id, int):
        raise ToolError("Document id must be an integer.")
    row = db.execute("SELECT * FROM documents WHERE id = ?", (document_id,)).fetchone()
    if row is None:
        raise ToolError("Document not found.")
    if "title" not in args and "content" not in args:
        raise ToolError("Provide a title or content to change.")
    title = _text(args.get("title", row["title"]), "Title", 200) or "Untitled document"
    content = _content(args.get("content", row["content"]), 500000)
    db.execute("UPDATE documents SET title=?,content=?,updated_at=? WHERE id=?", (title, content, now_str(), document_id))
    return {"updated": True, "document": _row_dict(db.execute("SELECT * FROM documents WHERE id=?", (document_id,)).fetchone())}


def _read_calendar_events(db, arguments):
    args = _arguments(arguments, {"date_from", "date_to", "query", "id", "include_archived"})
    include_archived = args.get("include_archived", False)
    if not isinstance(include_archived, bool):
        raise ToolError("include_archived must be true or false.")
    date_from = _date(args.get("date_from"), "Start date", optional=True)
    date_to = _date(args.get("date_to"), "End date", optional=True)
    if date_from and date_to and date_to < date_from:
        raise ToolError("End date must not be before start date.")
    conditions = []
    params = []
    if not include_archived:
        conditions.append("archived=0")
    if date_from:
        conditions.append("start_at >= ?")
        params.append(f"{date_from} 00:00:00")
    elif "id" not in args and not args.get("query"):
        conditions.append("start_at >= ?")
        params.append(f"{now_str()[:10]} 00:00:00")
    if date_to:
        day_after = datetime.strptime(date_to, "%Y-%m-%d").date() + timedelta(days=1)
        conditions.append("start_at < ?")
        params.append(f"{day_after.isoformat()} 00:00:00")
    if "id" in args:
        if isinstance(args["id"], bool) or not isinstance(args["id"], int):
            raise ToolError("Event id must be an integer.")
        conditions.append("id=?")
        params.append(args["id"])
    query = _text(args.get("query", ""), "Search query", 200)
    if query:
        conditions.append("(lower(title) LIKE ? OR lower(description) LIKE ?)")
        params.extend((f"%{query.casefold()}%", f"%{query.casefold()}%"))
    where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    rows = db.execute(
        f"SELECT * FROM events {where} ORDER BY start_at ASC LIMIT 100", params
    ).fetchall()
    return {"events": [_event_dict(row) for row in rows]}


def _event_dict(row):
    event = _row_dict(row)
    if event:
        event.pop("category", None)
    return event


def _create_calendar_event(db, arguments):
    allowed = {"title", "date", "start_time", "end_time", "description"}
    args = _arguments(arguments, allowed, {"title", "date"})
    title = _text(args["title"], "Event title", 200, required=True)
    day = _date(args["date"], "Event date")
    # Match the calendar form/API default so a date-only event can be saved.
    start = _time(args.get("start_time"), "Start time", fallback="09:00")
    end = _time(args.get("end_time"), "End time")
    if end and end <= start:
        raise ToolError("End time must be later than start time.")
    description = _text(args.get("description", ""), "Event description", 2000)
    cursor = db.execute(
        """INSERT INTO events (title, description, start_at, end_at, created_at)
           VALUES (?, ?, ?, ?, ?)""",
        (
            title,
            description,
            f"{day} {start}:00",
            f"{day} {end}:00" if end else None,
            now_str(),
        ),
    )
    return {"event": _event_dict(db.execute("SELECT * FROM events WHERE id = ?", (cursor.lastrowid,)).fetchone())}


def _update_calendar_event(db, arguments):
    allowed = {"id", "title", "date", "start_time", "end_time", "description"}
    args = _arguments(arguments, allowed, {"id"})
    event_id = args["id"]
    if isinstance(event_id, bool) or not isinstance(event_id, int):
        raise ToolError("Event id must be an integer.")
    row = db.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
    if row is None:
        raise ToolError("Calendar event not found.")
    day = _date(args.get("date", row["start_at"][:10]), "Event date")
    start_value = args.get("start_time", row["start_at"][11:16])
    start_time = _time(start_value, "Start time")
    if start_time is None:
        raise ToolError("Start time must use HH:MM.")
    if "end_time" in args:
        end_value = args["end_time"]
    else:
        end_value = row["end_at"][11:16] if row["end_at"] else None
    end_time = _time(end_value, "End time")
    if end_value not in (None, "") and end_time is None:
        raise ToolError("End time must use HH:MM.")
    if end_time and end_time <= start_time:
        raise ToolError("End time must be later than start time.")
    title = _text(args.get("title", row["title"]), "Event title", 200, required=True)
    description = _text(args.get("description", row["description"]), "Event description", 2000)
    db.execute(
        "UPDATE events SET title = ?, description = ?, start_at = ?, end_at = ? WHERE id = ?",
        (title, description, f"{day} {start_time}:00", f"{day} {end_time}:00" if end_time else None, event_id),
    )
    return {"event": _event_dict(db.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone())}


def _delete_calendar_event(db, arguments):
    args = _arguments(arguments, {"id"}, {"id"})
    event_id = args["id"]
    if isinstance(event_id, bool) or not isinstance(event_id, int):
        raise ToolError("Event id must be an integer.")
    row = db.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
    if row is None:
        raise ToolError("Calendar event not found.")
    db.execute("DELETE FROM events WHERE id = ?", (event_id,))
    return {"deleted_event": _event_dict(row)}


def _read_memory(db, arguments):
    args = _arguments(arguments, {"query"}, {"query"})
    query = _text(args["query"], "Query", 500, required=True)
    return {"memories": relevant_memories(db, query, limit=5, max_characters=2800)}


def _read_memories(db, arguments):
    args = _arguments(arguments, {"query", "include_inactive", "limit"})
    query = _text(args.get("query", ""), "Query", 500)
    include_inactive = args.get("include_inactive", False)
    if not isinstance(include_inactive, bool):
        raise ToolError("include_inactive must be true or false.")
    try:
        limit = min(max(int(args.get("limit", 20)), 1), 50)
    except (TypeError, ValueError):
        raise ToolError("Memory result limit must be an integer.")
    clauses, values = [], []
    if not include_inactive:
        clauses.append("active=1 AND approved=1")
    if query:
        clauses.append("(lower(content) LIKE ? OR lower(category) LIKE ?)")
        values.extend((f"%{query.casefold()}%", f"%{query.casefold()}%"))
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    rows = db.execute(
        "SELECT id,content,category,active,approved,created_at,updated_at FROM memories"
        + where + " ORDER BY updated_at DESC,id DESC LIMIT ?",
        (*values, limit),
    ).fetchall()
    return {"memories": [_row_dict(row) for row in rows]}


def _save_memory(db, arguments):
    args = _arguments(arguments, {"content", "category"}, {"content"})
    content = _text(args["content"], "Memory", 2000, required=True)
    category = args.get("category", "general")
    if category == "personal":
        category = "fact"
    if category not in MEMORY_CATEGORIES:
        raise ToolError(
            "Memory category must be one of: " + ", ".join(MEMORY_CATEGORIES) + "."
        )
    result = save_memory_entry(db, content, category, approved=True, source="tool")
    if not result.get("saved") and result.get("reason") == "sensitive":
        raise ToolError("Memory was not saved because it appears to contain a secret or credential.")
    if result.get("reason") == "already_saved":
        result["note"] = "This note is already stored in long-term memory."
    return result


def _update_memory(db, arguments):
    args = _arguments(arguments, {"id", "content", "category", "active", "approved"}, {"id"})
    memory_id = args["id"]
    if isinstance(memory_id, bool) or not isinstance(memory_id, int):
        raise ToolError("Memory id must be an integer.")
    row = db.execute("SELECT * FROM memories WHERE id=?", (memory_id,)).fetchone()
    if row is None:
        raise ToolError("Memory not found.")
    updates = {}
    if "content" in args:
        content = _text(args["content"], "Memory", 2000, required=True)
        if re.search(r"\b(?:password|passcode|secret|api[ _-]?key|token|credential|private[ _-]?key)\b", content, re.I):
            raise ToolError("Memory was not updated because it appears to contain a secret or credential.")
        updates["content"] = content
    if "category" in args:
        category = args["category"]
        if category == "personal":
            category = "fact"
        if category not in MEMORY_CATEGORIES:
            raise ToolError("Choose a valid memory category.")
        updates["category"] = category
    for key in ("active", "approved"):
        if key in args:
            if not isinstance(args[key], bool):
                raise ToolError(f"{key} must be true or false.")
            updates[key] = int(args[key])
    if not updates:
        raise ToolError("Provide a memory field to update.")
    if updates.get("approved") == 1:
        updates["active"] = 1
    updates["updated_at"] = now_str()
    db.execute(
        "UPDATE memories SET " + ",".join(f"{key}=?" for key in updates) + " WHERE id=?",
        (*updates.values(), memory_id),
    )
    return {"updated": True, "memory": _row_dict(db.execute(
        "SELECT * FROM memories WHERE id=?", (memory_id,)
    ).fetchone())}


def _set_memory_active(db, arguments, active):
    args = _arguments(arguments, {"id"}, {"id"})
    memory_id = args["id"]
    if isinstance(memory_id, bool) or not isinstance(memory_id, int):
        raise ToolError("Memory id must be an integer.")
    row = db.execute("SELECT * FROM memories WHERE id=?", (memory_id,)).fetchone()
    if row is None:
        raise ToolError("Memory not found.")
    if active and not row["approved"]:
        raise ToolError("This memory must be approved before it can be restored.")
    db.execute("UPDATE memories SET active=?,updated_at=? WHERE id=?", (int(active), now_str(), memory_id))
    return {"restored" if active else "archived": True, "memory": _row_dict(
        db.execute("SELECT * FROM memories WHERE id=?", (memory_id,)).fetchone()
    )}


def _archive_memory(db, arguments):
    return _set_memory_active(db, arguments, False)


def _restore_memory(db, arguments):
    return _set_memory_active(db, arguments, True)


def _delete_memory(db, arguments):
    args = _arguments(arguments, {"id"}, {"id"})
    memory_id = args["id"]
    if isinstance(memory_id, bool) or not isinstance(memory_id, int):
        raise ToolError("Memory id must be an integer.")
    row = db.execute("SELECT * FROM memories WHERE id=?", (memory_id,)).fetchone()
    if row is None:
        raise ToolError("Memory not found.")
    db.execute("DELETE FROM memories WHERE id=?", (memory_id,))
    return {"deleted": True, "id": memory_id, "content": row["content"]}


def _note_labels(value):
    if value is None:
        return []
    if isinstance(value, str):
        value = value.split(",")
    if not isinstance(value, list):
        raise ToolError("Note labels must be a list or comma-separated text.")
    labels = []
    for label in value:
        if not isinstance(label, str):
            raise ToolError("Each note label must be text.")
        label = label.strip().lstrip("#")
        if label and label.casefold() not in {item.casefold() for item in labels}:
            if len(label) > 40:
                raise ToolError("Note labels must be 40 characters or fewer.")
            labels.append(label)
    if len(labels) > 20:
        raise ToolError("A note can have up to 20 labels.")
    return labels


def _note_dict(row):
    note = _row_dict(row)
    if note:
        try:
            note["labels"] = json.loads(note.get("labels") or "[]")
        except (TypeError, json.JSONDecodeError):
            note["labels"] = []
    return note


def _read_notes(db, arguments):
    args = _arguments(arguments, {"query", "view", "limit"})
    query = _text(args.get("query", ""), "Search query", 500)
    view = args.get("view", "all")
    if view not in ("all", "pinned", "archive", "trash"):
        raise ToolError("Note view must be all, pinned, archive, or trash.")
    try:
        limit = min(max(int(args.get("limit", 10)), 1), 20)
    except (TypeError, ValueError):
        limit = 10
    clauses, params = [], []
    if view == "trash":
        clauses.append("trashed_at IS NOT NULL")
    else:
        clauses.append("trashed_at IS NULL")
        if view == "archive":
            clauses.append("archived=1")
        else:
            clauses.append("archived=0")
            if view == "pinned":
                clauses.append("pinned=1")
    if query:
        clauses.append("(lower(title) LIKE ? OR lower(content) LIKE ? OR lower(labels) LIKE ?)")
        needle = f"%{query.casefold()}%"
        params.extend((needle, needle, needle))
    rows = db.execute(
        "SELECT * FROM notes WHERE " + " AND ".join(clauses)
        + " ORDER BY pinned DESC, updated_at DESC, id DESC LIMIT ?",
        (*params, limit),
    ).fetchall()
    return {"view": view, "query": query, "notes": [_note_dict(row) for row in rows]}


def _read_note(db, arguments):
    args = _arguments(arguments, {"id"}, {"id"})
    note_id = args["id"]
    if isinstance(note_id, bool) or not isinstance(note_id, int):
        raise ToolError("Note id must be an integer.")
    row = db.execute("SELECT * FROM notes WHERE id=? AND trashed_at IS NULL", (note_id,)).fetchone()
    if row is None:
        raise ToolError("Note not found. Search notes first to get its id.")
    return {"note": _note_dict(row)}


def _create_note(db, arguments):
    args = _arguments(arguments, {"title", "content", "color", "labels", "pinned"}, {"content"})
    title = _text(args.get("title", ""), "Note title", 200)
    content = args["content"]
    if not isinstance(content, str) or len(content) > 10000:
        raise ToolError("Note content must be 10,000 characters or fewer.")
    color = args.get("color", "default")
    if color not in NOTE_COLORS:
        raise ToolError("Choose a valid note color.")
    pinned = args.get("pinned", False)
    if not isinstance(pinned, bool):
        raise ToolError("Pinned must be true or false.")
    labels = _note_labels(args.get("labels"))
    timestamp = now_str()
    cursor = db.execute(
        "INSERT INTO notes(title,content,color,labels,pinned,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
        (title, content, color, json.dumps(labels, ensure_ascii=False), int(pinned), timestamp, timestamp),
    )
    return {"created": True, "note": _note_dict(db.execute("SELECT * FROM notes WHERE id=?", (cursor.lastrowid,)).fetchone())}


def _update_note(db, arguments):
    allowed = {"id", "title", "content", "color", "labels", "pinned", "archived"}
    args = _arguments(arguments, allowed, {"id"})
    note_id = args["id"]
    if isinstance(note_id, bool) or not isinstance(note_id, int):
        raise ToolError("Note id must be an integer.")
    row = db.execute("SELECT * FROM notes WHERE id=? AND trashed_at IS NULL", (note_id,)).fetchone()
    if row is None:
        raise ToolError("Note not found.")
    current = _note_dict(row)
    title = _text(args.get("title", current["title"]), "Note title", 200)
    content = args.get("content", current["content"])
    if not isinstance(content, str) or len(content) > 10000:
        raise ToolError("Note content must be 10,000 characters or fewer.")
    color = args.get("color", current["color"])
    if color not in NOTE_COLORS:
        raise ToolError("Choose a valid note color.")
    labels = _note_labels(args.get("labels", current["labels"]))
    pinned = args.get("pinned", bool(current["pinned"]))
    archived = args.get("archived", bool(current["archived"]))
    if not isinstance(pinned, bool) or not isinstance(archived, bool):
        raise ToolError("Pinned and archived must be true or false.")
    db.execute(
        "UPDATE notes SET title=?,content=?,color=?,labels=?,pinned=?,archived=?,updated_at=? WHERE id=?",
        (title, content, color, json.dumps(labels, ensure_ascii=False), int(pinned), int(archived), now_str(), note_id),
    )
    return {"updated": True, "note": _note_dict(db.execute("SELECT * FROM notes WHERE id=?", (note_id,)).fetchone())}


def _delete_note(db, arguments):
    args = _arguments(arguments, {"id", "permanent"}, {"id"})
    note_id = args["id"]
    permanent = args.get("permanent", False)
    if isinstance(note_id, bool) or not isinstance(note_id, int):
        raise ToolError("Note id must be an integer.")
    if not isinstance(permanent, bool):
        raise ToolError("Permanent must be true or false.")
    if permanent:
        cursor = db.execute("DELETE FROM notes WHERE id=? AND trashed_at IS NOT NULL", (note_id,))
        if not cursor.rowcount:
            raise ToolError("Move the note to trash before permanently deleting it.")
        return {"deleted_permanently": True, "id": note_id}
    cursor = db.execute(
        "UPDATE notes SET trashed_at=?,archived=0,pinned=0,updated_at=? WHERE id=? AND trashed_at IS NULL",
        (now_str(), now_str(), note_id),
    )
    if not cursor.rowcount:
        raise ToolError("Note not found.")
    return {"moved_to_trash": True, "id": note_id, "recoverable": True}


def _restore_note(db, arguments):
    args = _arguments(arguments, {"id"}, {"id"})
    note_id = args["id"]
    if isinstance(note_id, bool) or not isinstance(note_id, int):
        raise ToolError("Note id must be an integer.")
    row = db.execute("SELECT * FROM notes WHERE id=?", (note_id,)).fetchone()
    if row is None:
        raise ToolError("Note not found.")
    if row["trashed_at"] is not None:
        db.execute(
            "UPDATE notes SET trashed_at=NULL,archived=0,updated_at=? WHERE id=?",
            (now_str(), note_id),
        )
    elif row["archived"]:
        db.execute(
            "UPDATE notes SET archived=0,updated_at=? WHERE id=?",
            (now_str(), note_id),
        )
    else:
        raise ToolError("Note is not archived or in trash.")
    return {"restored": True, "note": _note_dict(db.execute("SELECT * FROM notes WHERE id=?", (note_id,)).fetchone())}


def _archive_note(db, arguments):
    args = _arguments(arguments, {"id"}, {"id"})
    return _update_note(db, {"id": args["id"], "archived": True})


def _experience_dict(row):
    item = _row_dict(row)
    if item:
        for key, fallback in (("execution_steps", "[]"), ("tools_used", "[]"), ("parameters", "{}")):
            try:
                item[key] = json.loads(item.get(key) or fallback)
            except (TypeError, json.JSONDecodeError):
                item[key] = json.loads(fallback)
    return item


def _read_experiences(db, arguments):
    args = _arguments(arguments, {"query", "include_archived", "limit"})
    query = _text(args.get("query", ""), "Experience search", 500)
    include_archived = args.get("include_archived", False)
    if not isinstance(include_archived, bool):
        raise ToolError("include_archived must be true or false.")
    try:
        limit = min(max(int(args.get("limit", 10)), 1), 30)
    except (TypeError, ValueError):
        limit = 10
    clauses, params = [], []
    if not include_archived:
        clauses.append("archived=0")
    if query:
        needle = f"%{query.casefold()}%"
        clauses.append("(lower(title) LIKE ? OR lower(original_request) LIKE ? OR lower(successful_methods) LIKE ?)")
        params.extend((needle, needle, needle))
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    rows = db.execute(
        "SELECT * FROM experiences" + where + " ORDER BY successful_uses DESC, last_used_at DESC, id DESC LIMIT ?",
        (*params, limit),
    ).fetchall()
    return {"experiences": [_experience_dict(row) for row in rows]}


def _read_learning_history(db, arguments):
    args = _arguments(arguments, {"query", "limit"})
    query = _text(args.get("query", ""), "History search", 500)
    try:
        limit = min(max(int(args.get("limit", 15)), 1), 50)
    except (TypeError, ValueError):
        limit = 15
    if query:
        needle = f"%{query.casefold()}%"
        rows = db.execute(
            "SELECT * FROM learning_history WHERE lower(title) LIKE ? OR lower(details) LIKE ? ORDER BY id DESC LIMIT ?",
            (needle, needle, limit),
        ).fetchall()
    else:
        rows = db.execute("SELECT * FROM learning_history ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return {"history": [_row_dict(row) for row in rows]}


def _create_experience(db, arguments):
    from .learning import CATEGORIES

    args = _arguments(arguments, {
        "title", "category", "original_request", "task_description", "execution_steps",
        "tools_used", "successful_methods", "mistakes_solutions", "parameters",
    }, {"title", "original_request", "successful_methods"})
    title = _text(args["title"], "Experience title", 160, required=True)
    original_request = _text(args["original_request"], "Original request", 2000, required=True)
    category = args.get("category", "general productivity")
    if category not in CATEGORIES:
        raise ToolError("Choose a valid Evolution category.")
    steps = args.get("execution_steps", [])
    tools = args.get("tools_used", [])
    parameters = args.get("parameters", {})
    if not isinstance(steps, list) or any(not isinstance(item, str) for item in steps):
        raise ToolError("execution_steps must be a list of text steps.")
    if not isinstance(tools, list) or any(not isinstance(item, str) for item in tools):
        raise ToolError("tools_used must be a list of tool names.")
    if not isinstance(parameters, dict):
        raise ToolError("parameters must be an object.")
    methods = _text(args["successful_methods"], "Successful method", 4000, required=True)
    timestamp = now_str()
    cursor = db.execute(
        """INSERT INTO experiences(title,category,original_request,task_description,execution_steps,tools_used,
           successful_methods,mistakes_solutions,parameters,confidence,successful_uses,created_at,updated_at)
           VALUES(?,?,?,?,?,?,?,?,?,0.5,0,?,?)""",
        (title, category, original_request, _text(args.get("task_description", ""), "Task description", 2000),
         json.dumps(steps, ensure_ascii=False), json.dumps(tools, ensure_ascii=False), methods,
         _text(args.get("mistakes_solutions", ""), "Issues and solutions", 4000),
         json.dumps(parameters, ensure_ascii=False), timestamp, timestamp),
    )
    db.execute("INSERT INTO learning_history(record_type,title,details,created_at) VALUES('experience_created',?,?,?)", (title, "Added from an explicit assistant request.", timestamp))
    return {"created": True, "experience": _experience_dict(db.execute("SELECT * FROM experiences WHERE id=?", (cursor.lastrowid,)).fetchone())}


def _update_experience(db, arguments):
    from .learning import CATEGORIES

    allowed = {"id", "title", "category", "original_request", "task_description", "execution_steps", "tools_used", "successful_methods", "mistakes_solutions", "parameters", "archived"}
    args = _arguments(arguments, allowed, {"id"})
    item_id = args["id"]
    if isinstance(item_id, bool) or not isinstance(item_id, int):
        raise ToolError("Experience id must be an integer.")
    row = db.execute("SELECT * FROM experiences WHERE id=?", (item_id,)).fetchone()
    if row is None:
        raise ToolError("Experience not found.")
    text_fields = {"title": (160, True), "original_request": (2000, True), "task_description": (2000, False), "successful_methods": (4000, False), "mistakes_solutions": (4000, False)}
    updates = {}
    for key, (maximum, required) in text_fields.items():
        if key in args:
            updates[key] = _text(args[key], key.replace("_", " "), maximum, required=required)
    if "category" in args:
        if args["category"] not in CATEGORIES:
            raise ToolError("Choose a valid Evolution category.")
        updates["category"] = args["category"]
    for key in ("execution_steps", "tools_used"):
        if key in args:
            if not isinstance(args[key], list) or any(not isinstance(item, str) for item in args[key]):
                raise ToolError(f"{key} must be a list of text values.")
            updates[key] = json.dumps(args[key], ensure_ascii=False)
    if "parameters" in args:
        if not isinstance(args["parameters"], dict):
            raise ToolError("parameters must be an object.")
        updates["parameters"] = json.dumps(args["parameters"], ensure_ascii=False)
    if "archived" in args:
        if not isinstance(args["archived"], bool):
            raise ToolError("archived must be true or false.")
        updates["archived"] = int(args["archived"])
    if not updates:
        raise ToolError("Provide at least one experience field to update.")
    updates["updated_at"] = now_str()
    db.execute("UPDATE experiences SET " + ",".join(f"{column}=?" for column in updates) + " WHERE id=?", (*updates.values(), item_id))
    db.execute("INSERT INTO learning_history(record_type,title,details,created_at) VALUES('experience_updated',?,?,?)", (updates.get("title", row["title"]), "Experience updated with an explicit assistant request.", now_str()))
    return {"updated": True, "experience": _experience_dict(db.execute("SELECT * FROM experiences WHERE id=?", (item_id,)).fetchone())}


def _delete_experience(db, arguments):
    args = _arguments(arguments, {"id"}, {"id"})
    item_id = args["id"]
    if isinstance(item_id, bool) or not isinstance(item_id, int):
        raise ToolError("Experience id must be an integer.")
    row = db.execute("SELECT title FROM experiences WHERE id=?", (item_id,)).fetchone()
    if row is None:
        raise ToolError("Experience not found.")
    db.execute("DELETE FROM experiences WHERE id=?", (item_id,))
    db.execute("INSERT INTO learning_history(record_type,title,details,created_at) VALUES('experience_deleted',?,?,?)", (row["title"], "Experience deleted by explicit request.", now_str()))
    return {"deleted": True, "id": item_id, "title": row["title"]}


def _create_task(db, arguments):
    args = _arguments(arguments, {"title", "notes", "priority", "category", "due_date", "due_time", "project_id"}, {"title"})
    title = _text(args["title"], "Title", 240, required=True)
    due_date = _date(args.get("due_date"), "Due date", optional=True)
    due_time = _time(args.get("due_time"), "Due time")
    priority = args.get("priority", "normal")
    if priority not in ("low", "normal", "high"):
        raise ToolError("Choose low, normal, or high priority.")
    project_id = args.get("project_id")
    if project_id is not None:
        if isinstance(project_id, bool) or not isinstance(project_id, int):
            raise ToolError("Project id must be an integer.")
        if not db.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone():
            raise ToolError("Project not found.")
    cursor = db.execute("INSERT INTO tasks(title,notes,priority,category,due_date,due_time,project_id,created_at) VALUES(?,?,?,?,?,?,?,?)", (title, _text(args.get("notes", ""), "Notes", 4000), priority, _text(args.get("category", "general"), "Category", 40), due_date, due_time, project_id, now_str()))
    return {"task": _row_dict(db.execute("SELECT * FROM tasks WHERE id=?", (cursor.lastrowid,)).fetchone())}


def _read_tasks(db, arguments):
    args = _arguments(arguments, {"status", "query", "limit", "include_archived"})
    status = args.get("status")
    if status not in (None, "pending", "completed"):
        raise ToolError("Status must be pending or completed.")
    query = _text(args.get("query", ""), "Search query", 240)
    limit = _limit(args, "limit", 100, 100)
    include_archived = args.get("include_archived", False)
    if not isinstance(include_archived, bool):
        raise ToolError("include_archived must be true or false.")
    clauses, params = [], []
    if not include_archived:
        clauses.append("archived=0")
    if status:
        clauses.append("status=?")
        params.append(status)
    if query:
        clauses.append("(lower(title) LIKE ? OR lower(notes) LIKE ?)")
        params.extend((f"%{query.casefold()}%", f"%{query.casefold()}%"))
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    rows = db.execute(
        "SELECT * FROM tasks" + where + " ORDER BY due_date,due_time,id DESC LIMIT ?",
        (*params, limit),
    ).fetchall()
    return {"tasks": [dict(row) for row in rows]}


def _update_task(db, arguments):
    args = _arguments(arguments, {"id", "title", "notes", "status", "priority", "category", "due_date", "due_time", "project_id"}, {"id"})
    task_id = args["id"]
    if isinstance(task_id, bool) or not isinstance(task_id, int):
        raise ToolError("Task id must be an integer.")
    row = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    if row is None:
        raise ToolError("Task not found.")
    updates = {}
    for key in ("title", "notes", "category"):
        if key in args:
            updates[key] = _text(args[key], key.title(), 240 if key == "title" else 4000 if key == "notes" else 40, required=(key == "title"))
    if "status" in args:
        if args["status"] not in ("pending", "completed"):
            raise ToolError("Status must be pending or completed.")
        updates["status"] = args["status"]
        updates["completed_at"] = now_str() if args["status"] == "completed" else None
    if "priority" in args:
        if args["priority"] not in ("low", "normal", "high"):
            raise ToolError("Choose low, normal, or high priority.")
        updates["priority"] = args["priority"]
    if "due_date" in args:
        updates["due_date"] = _date(args["due_date"], "Due date", optional=True)
    if "due_time" in args:
        updates["due_time"] = _time(args["due_time"], "Due time")
    if "project_id" in args:
        project_id = args["project_id"]
        if project_id is not None:
            if isinstance(project_id, bool) or not isinstance(project_id, int):
                raise ToolError("Project id must be an integer.")
            if not db.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone():
                raise ToolError("Project not found.")
        updates["project_id"] = project_id
    if not updates:
        raise ToolError("Provide at least one task field to update.")
    db.execute("UPDATE tasks SET " + ",".join(f"{key}=?" for key in updates) + " WHERE id=?", (*updates.values(), task_id))
    return {"task": _row_dict(db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone())}


def _delete_task(db, arguments):
    args = _arguments(arguments, {"id"}, {"id"})
    if isinstance(args["id"], bool) or not isinstance(args["id"], int):
        raise ToolError("Task id must be an integer.")
    row = db.execute("SELECT title FROM tasks WHERE id=?", (args["id"],)).fetchone()
    if row is None:
        raise ToolError("Task not found.")
    db.execute("DELETE FROM tasks WHERE id=?", (args["id"],))
    return {"deleted": True, "id": args["id"], "title": row["title"]}


def _read_projects(db, arguments):
    args = _arguments(arguments, {"status", "query"})
    status = args.get("status")
    if status not in (None, "active", "archived"):
        raise ToolError("Project status must be active or archived.")
    query = _text(args.get("query", ""), "Search query", 200)
    clauses, params = [], []
    if status:
        clauses.append("status=?"); params.append(status)
    if query:
        clauses.append("(name LIKE ? OR description LIKE ? OR notes LIKE ?)"); params.extend([f"%{query}%"] * 3)
    rows = db.execute("SELECT * FROM projects" + (" WHERE " + " AND ".join(clauses) if clauses else "") + " ORDER BY updated_at DESC LIMIT 100", params).fetchall()
    return {"projects": [_row_dict(row) for row in rows]}


def _create_project(db, arguments):
    args = _arguments(arguments, {"name", "description", "notes", "deadline"}, {"name"})
    name = _text(args["name"], "Project name", 160, required=True)
    description = _text(args.get("description", ""), "Description", 4000)
    notes = _text(args.get("notes", ""), "Notes", 10000)
    deadline = _date(args.get("deadline"), "Deadline", optional=True)
    timestamp = now_str()
    cur = db.execute("INSERT INTO projects(name,description,notes,deadline,created_at,updated_at) VALUES(?,?,?,?,?,?)", (name, description, notes, deadline, timestamp, timestamp))
    return {"project": _row_dict(db.execute("SELECT * FROM projects WHERE id=?", (cur.lastrowid,)).fetchone())}


def _update_project(db, arguments):
    args = _arguments(arguments, {"id", "name", "description", "notes", "status", "deadline"}, {"id"})
    if isinstance(args["id"], bool) or not isinstance(args["id"], int):
        raise ToolError("Project id must be an integer.")
    row = db.execute("SELECT * FROM projects WHERE id=?", (args["id"],)).fetchone()
    if row is None:
        raise ToolError("Project not found.")
    updates = {}
    for key, limit in (("name", 160), ("description", 4000), ("notes", 10000)):
        if key in args: updates[key] = _text(args[key], key.title(), limit, required=key == "name")
    if "status" in args:
        if args["status"] not in ("active", "archived"): raise ToolError("Project status must be active or archived.")
        updates["status"] = args["status"]
    if "deadline" in args: updates["deadline"] = _date(args["deadline"], "Deadline", optional=True)
    if not updates: raise ToolError("Provide at least one project field to update.")
    updates["updated_at"] = now_str()
    db.execute("UPDATE projects SET " + ",".join(f"{key}=?" for key in updates) + " WHERE id=?", (*updates.values(), args["id"]))
    return {"project": _row_dict(db.execute("SELECT * FROM projects WHERE id=?", (args["id"],)).fetchone())}


def _delete_project(db, arguments):
    args = _arguments(arguments, {"id"}, {"id"})
    if isinstance(args["id"], bool) or not isinstance(args["id"], int): raise ToolError("Project id must be an integer.")
    row = db.execute("SELECT name FROM projects WHERE id=?", (args["id"],)).fetchone()
    if row is None: raise ToolError("Project not found.")
    db.execute("DELETE FROM projects WHERE id=?", (args["id"],))
    return {"deleted": True, "id": args["id"], "name": row["name"]}


def _delete_document(db, arguments):
    args = _arguments(arguments, {"id"}, {"id"})
    if isinstance(args["id"], bool) or not isinstance(args["id"], int): raise ToolError("Document id must be an integer.")
    row = db.execute("SELECT title FROM documents WHERE id=?", (args["id"],)).fetchone()
    if row is None: raise ToolError("Document not found.")
    db.execute("DELETE FROM documents WHERE id=?", (args["id"],))
    return {"deleted": True, "id": args["id"], "title": row["title"]}


def _read_settings(db, arguments):
    _arguments(arguments, {})
    return {"settings": {row["key"]: row["value"] for row in db.execute("SELECT key,value FROM settings")}}


def _update_settings(db, arguments):
    args = _arguments(arguments, {"theme", "accent", "font", "operator_name", "temperature", "system_prompt", "web_search_enabled", "thinking_enabled", "use_memory", "automatic_learning", "memory_auto_extract", "event_reminder_minutes"})
    allowed = {"theme": {"dark", "oled", "light", "nord"}, "accent": {"violet", "emerald", "cyan", "amber", "rose", "monochrome"}, "font": {"jetbrains", "sans", "plex"}, "web_search_enabled": {"0", "1"}, "thinking_enabled": {"0", "1"}, "use_memory": {"0", "1"}, "automatic_learning": {"0", "1"}, "memory_auto_extract": {"0", "1"}, "event_reminder_minutes": {"0", "5", "10", "15", "30", "60"}}
    if not args: raise ToolError("Provide at least one setting to update.")
    for key, value in args.items():
        if key == "temperature":
            try: value = str(min(max(float(value), 0), 2))
            except (TypeError, ValueError) as error: raise ToolError("Temperature must be between 0 and 2.") from error
        elif key == "system_prompt": value = _text(value, "System prompt", 4000)
        elif key == "operator_name": value = _text(value, "Display name", 80, required=True)
        elif key in allowed:
            value = str(value)
            if value not in allowed[key]: raise ToolError(f"Invalid value for {key}.")
        db.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
    return {"updated": list(args)}



def _web_search(db, arguments):
    args = _arguments(arguments, {"query", "max_results"}, {"query"})
    query = _text(args["query"], "Query", 200, required=True)
    if len(query) < 2:
        raise ToolError("Web search query must contain at least two characters.")
    setting = db.execute(
        "SELECT value FROM settings WHERE key='web_search_enabled'"
    ).fetchone()
    if setting is not None and setting["value"] != "1":
        return {
            "source": "web_search",
            "query": query,
            "results": [],
            "ok": False,
            "error": "Web search is disabled in Settings.",
            "disabled": True,
            "offline": False,
        }
    max_results = 5
    if "max_results" in args:
        try:
            max_results = min(max(int(args["max_results"]), 1), 10)
        except (TypeError, ValueError):
            pass
    res = web_search.search(query, max_results=max_results)
    if not res["ok"]:
        return {
            "source": "web_search",
            "query": query,
            "results": [],
            "ok": False,
            "error": res.get("error") or "Web search unavailable.",
            "offline": res.get("offline", False),
        }
    return {
        "source": "web_search",
        "query": query,
        "results": res["results"],
        "count": len(res["results"]),
        "ok": True,
    }


def _fetch_webpage(db, arguments):
    args = _arguments(arguments, {"url"}, {"url"})
    url = _text(args["url"], "URL", 1000, required=True)
    res = web_search.fetch_page_text(url)
    if not res["ok"]:
        return {"source": "web_fetch", "url": url, "ok": False, "error": res.get("error")}
    return {"source": "web_fetch", "url": url, "ok": True, "text": res["text"], "content": res["text"]}


_file_locks_guard = threading.Lock()
_file_locks = {}


def _file_lock(target):
    """Return one lock per canonical file so read-modify-write stays ordered."""
    key = str(target)
    with _file_locks_guard:
        lock = _file_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _file_locks[key] = lock
        return lock


def _atomic_write_text(target, content):
    """Write a workspace file without leaving a half-written file on failure."""
    target.parent.mkdir(parents=True, exist_ok=True)
    handle = None
    temporary = None
    try:
        handle = tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=target.parent,
            prefix=f".{target.name}.", suffix=".tmp", delete=False,
        )
        temporary = Path(handle.name)
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())
        handle.close()
        handle = None
        os.replace(temporary, target)
    except OSError as error:
        raise ToolError(f"Could not write file: {error}") from error
    finally:
        if handle is not None:
            handle.close()
        if temporary is not None and temporary.exists():
            try:
                temporary.unlink()
            except OSError:
                pass


def _safe_file_target(rel_path, workspace_root):
    root = Path(workspace_root or DEFAULT_WORKSPACE_ROOT).resolve()
    clean_path = (rel_path or "").strip().lstrip("/" + chr(92))
    if not clean_path:
        raise ToolError("File path cannot be empty.")
    target = (root / clean_path).resolve()
    try:
        relative = target.relative_to(root)
    except ValueError:
        raise ToolError("Access denied: path is outside authorized workspace directory.")
    for part in relative.parts:
        if part.startswith(".") or part in WORKSPACE_IGNORED_DIRECTORIES:
            raise ToolError(f"Access denied: path segment '{part}' is protected.")
    return target, root


def _read_local_file(db, arguments, workspace_root):
    args = _arguments(arguments, {"path"}, {"path"})
    path_str = _text(args["path"], "Path", 500, required=True)
    target, root = _safe_file_target(path_str, workspace_root)
    if not target.is_file():
        raise ToolError(f"File not found: {target.relative_to(root).as_posix()}")
    if target.suffix.lower() not in WORKSPACE_TEXT_EXTENSIONS:
        raise ToolError(f"Unsupported file extension '{target.suffix}'.")
    if target.stat().st_size > MAX_WORKSPACE_FILE_BYTES:
        raise ToolError("File exceeds maximum allowed size (256 KB).")
    try:
        content = target.read_text(encoding="utf-8", errors="replace")
    except OSError as error:
        raise ToolError(f"Could not read file: {error}")
    return {
        "path": target.relative_to(root).as_posix(),
        "size_bytes": len(content.encode("utf-8")),
        "content": content,
    }


def _create_local_file(db, arguments, workspace_root):
    args = _arguments(arguments, {"path", "content"}, {"path", "content"})
    path_str = _text(args["path"], "Path", 500, required=True)
    content = _content(args.get("content", ""), 200000)
    target, root = _safe_file_target(path_str, workspace_root)
    if target.suffix.lower() not in WORKSPACE_TEXT_EXTENSIONS:
        raise ToolError(f"Unsupported file extension '{target.suffix}'.")
    with _file_lock(target):
        if target.exists():
            return {
                "path": target.relative_to(root).as_posix(),
                "exists": True,
                "requires_user_approval": True,
                "proposal": {"path": target.relative_to(root).as_posix(), "content": content},
                "note": "File already exists. User confirmation required to overwrite.",
            }
        _atomic_write_text(target, content)
    return {
        "path": target.relative_to(root).as_posix(),
        "created": True,
        "bytes_written": len(content.encode("utf-8")),
    }


def _project_path(raw_path, workspace_root):
    root = Path(workspace_root or DEFAULT_WORKSPACE_ROOT).resolve()
    raw_path = _text(raw_path or ".", "Path", 1000, required=True)
    relative_input = Path(raw_path)
    if relative_input.is_absolute() or ".." in relative_input.parts:
        raise ToolError("Use a workspace-relative path inside the configured project workspace.")
    unresolved = root / relative_input
    cursor = root
    for part in relative_input.parts:
        if part in ("", "."):
            continue
        cursor = cursor / part
        if cursor.is_symlink():
            raise ToolError("Access denied: project tools do not follow symbolic links.")
    target = unresolved.resolve()
    try:
        relative = target.relative_to(root)
    except ValueError as error:
        raise ToolError("Access denied: path is outside the configured project workspace.") from error
    for part in relative.parts:
        if part.startswith(".") or part in WORKSPACE_IGNORED_DIRECTORIES:
            raise ToolError(f"Access denied: path segment '{part}' is protected.")
    return target, root


def _list_directory(db, arguments, workspace_root):
    args = _arguments(arguments, {"path"})
    target, root = _project_path(args.get("path", "."), workspace_root)
    if not target.is_dir():
        raise ToolError("Directory not found.")
    entries = []
    try:
        for item in sorted(target.iterdir(), key=lambda path: (not path.is_dir(), path.name.casefold())):
            if item.is_symlink() or item.name.startswith(".") or item.name in WORKSPACE_IGNORED_DIRECTORIES:
                continue
            kind = "dir" if item.is_dir() else "file"
            entries.append({"name": item.name, "type": kind})
            if len(entries) >= 200:
                break
    except OSError as error:
        raise ToolError(f"Could not list directory: {error}") from error
    return {"path": target.relative_to(root).as_posix() or ".", "entries": entries}


def _find_files(db, arguments, workspace_root):
    args = _arguments(arguments, {"path", "pattern"})
    root, workspace = _project_path(args.get("path", "."), workspace_root)
    if not root.is_dir():
        raise ToolError("Directory not found.")
    pattern = _text(args.get("pattern") or "**/*", "Pattern", 200)
    files = []
    scanned = 0
    for directory, child_dirs, file_names in os.walk(root, topdown=True, followlinks=False):
        current = Path(directory)
        child_dirs[:] = [
            name for name in child_dirs
            if not name.startswith(".") and name not in WORKSPACE_IGNORED_DIRECTORIES
            and not (current / name).is_symlink()
        ]
        for filename in file_names:
            if filename.startswith("."):
                continue
            scanned += 1
            relative = (current / filename).relative_to(workspace)
            matches = relative.match(pattern) or relative.name == pattern
            if not matches and pattern.startswith("**/"):
                matches = relative.match(pattern[3:])
            if matches:
                files.append(relative.as_posix())
                if len(files) >= 200:
                    return {"path": root.relative_to(workspace).as_posix() or ".", "files": files, "truncated": True}
            if scanned >= 10000:
                return {"path": root.relative_to(workspace).as_posix() or ".", "files": files, "truncated": True}
    return {"path": root.relative_to(workspace).as_posix() or ".", "files": files, "truncated": False}


def _search_project_files(db, arguments, workspace_root):
    args = _arguments(arguments, {"query", "path"}, {"query"})
    query = _text(args["query"], "Query", 200, required=True).casefold()
    if len(query) < 2:
        raise ToolError("Search query must contain at least two characters.")
    root, workspace = _project_path(args.get("path", "."), workspace_root)
    if not root.is_dir():
        raise ToolError("Directory not found.")
    matches = []
    scanned = 0
    for directory, child_dirs, file_names in os.walk(root, topdown=True, followlinks=False):
        current = Path(directory)
        child_dirs[:] = [
            name for name in child_dirs
            if not name.startswith(".") and name not in WORKSPACE_IGNORED_DIRECTORIES
            and not (current / name).is_symlink()
        ]
        for filename in file_names:
            path = current / filename
            if filename.startswith(".") or path.suffix.lower() not in WORKSPACE_TEXT_EXTENSIONS or path.is_symlink():
                continue
            scanned += 1
            if scanned > MAX_WORKSPACE_FILES_SCANNED:
                return {"matches": matches, "truncated": True}
            try:
                if path.stat().st_size > MAX_WORKSPACE_FILE_BYTES:
                    continue
                for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                    if query in line.casefold():
                        matches.append({
                            "path": path.resolve().relative_to(workspace).as_posix(),
                            "line": number,
                            "text": line[:500],
                        })
                        if len(matches) >= 100:
                            return {"matches": matches, "truncated": True}
            except OSError:
                continue
    return {"matches": matches, "truncated": False}


def _read_project_file(db, arguments, workspace_root):
    args = _arguments(arguments, {"path", "start_line", "end_line"}, {"path"})
    target, root = _project_path(args["path"], workspace_root)
    if not target.is_file() or target.suffix.lower() not in WORKSPACE_TEXT_EXTENSIONS:
        raise ToolError("File not found or unsupported file type.")
    if target.stat().st_size > MAX_WORKSPACE_FILE_BYTES:
        raise ToolError("File exceeds maximum allowed size (256 KB).")
    try:
        content = target.read_text(encoding="utf-8", errors="replace")
    except OSError as error:
        raise ToolError(f"Could not read file: {error}") from error
    if args.get("start_line") is not None or args.get("end_line") is not None:
        lines = content.splitlines()
        try:
            start = max(1, int(args.get("start_line", 1)))
            end = max(start, int(args.get("end_line", start + 199)))
        except (TypeError, ValueError) as error:
            raise ToolError("Line numbers must be integers.") from error
        content = "\n".join(f"{n}: {line}" for n, line in enumerate(lines[start - 1:end], start))
    return {"path": target.relative_to(root).as_posix(), "content": content[:100_000]}


def _write_project_file(db, arguments, workspace_root):
    args = _arguments(arguments, {"path", "content"}, {"path", "content"})
    path_str = _text(args["path"], "Path", 500, required=True)
    content = _content(args["content"], 200_000)
    target, root = _project_path(path_str, workspace_root)
    if target.suffix.lower() not in WORKSPACE_TEXT_EXTENSIONS:
        raise ToolError(f"Unsupported file extension '{target.suffix}'.")
    with _file_lock(target):
        _atomic_write_text(target, content)
    return {"path": target.relative_to(root).as_posix(), "bytes_written": len(content.encode("utf-8"))}


def _edit_project_file(db, arguments, workspace_root):
    args = _arguments(arguments, {"path", "old_text", "new_text", "replace_all"}, {"path", "old_text", "new_text"})
    target, root = _project_path(_text(args["path"], "Path", 500, required=True), workspace_root)
    if not target.is_file() or target.suffix.lower() not in WORKSPACE_TEXT_EXTENSIONS:
        raise ToolError("File not found or unsupported file type.")
    if target.stat().st_size > MAX_WORKSPACE_FILE_BYTES:
        raise ToolError("File exceeds maximum allowed size (256 KB).")
    old_text = _content(args["old_text"], 200_000)
    if not old_text:
        raise ToolError("Old text cannot be empty.")
    new_text = _content(args["new_text"], 200_000)
    with _file_lock(target):
        try:
            content = target.read_text(encoding="utf-8", errors="replace")
        except OSError as error:
            raise ToolError(f"Could not read file: {error}") from error
        count = content.count(old_text)
        if not count:
            raise ToolError("The exact old text was not found; the file was not changed.")
        if count > 1 and args.get("replace_all") is not True:
            raise ToolError(f"The text occurs {count} times; provide a more specific snippet or request replace_all.")
        updated = content.replace(old_text, new_text) if args.get("replace_all") else content.replace(old_text, new_text, 1)
        _atomic_write_text(target, updated)
    return {"path": target.relative_to(root).as_posix(), "replacements": count if args.get("replace_all") else 1}


def _run_project_command(db, arguments, workspace_root):
    args = _arguments(arguments, {"command", "cwd"}, {"command"})
    command = _text(args["command"], "Command", 10_000, required=True)
    cwd, _ = _project_path(args.get("cwd", "."), workspace_root)
    if not cwd.is_dir():
        raise ToolError("Command working directory does not exist.")
    try:
        result = subprocess.run(command, shell=True, cwd=cwd, text=True, capture_output=True, timeout=300)
        output = result.stdout or result.stderr
        return {"exit_code": result.returncode, "output": output[:30_000]}
    except subprocess.TimeoutExpired as error:
        output = error.stdout or error.stderr or ""
        if isinstance(output, bytes):
            output = output.decode("utf-8", "replace")
        return {"error": "Command timed out after 300 seconds.", "output": output[-30_000:]}
    except OSError as error:
        raise ToolError(f"Could not run command: {error}") from error


def _run_project_git(db, name, arguments, workspace_root):
    allowed = {
        "git_status": {"path"}, "git_diff": {"path", "staged"}, "git_log": {"path", "limit"},
        "git_show": {"path", "ref"}, "git_branch": {"path", "action", "name"},
        "git_stage": {"path", "paths"}, "git_commit": {"path", "message"},
    }
    required = {"git_branch": {"action"}, "git_stage": {"paths"}, "git_commit": {"message"}}
    args = _arguments(arguments, allowed[name], required.get(name, ()))
    cwd, _ = _project_path(args.get("path", "."), workspace_root)
    commands = {
        "git_status": ["git", "status", "--short", "--branch", "--untracked-files=all"],
        "git_diff": ["git", "diff", "--no-ext-diff"] + (["--cached"] if args.get("staged") is True else []),
    }
    if name == "git_log":
        try:
            limit = max(1, min(int(args.get("limit", 10)), 30))
        except (TypeError, ValueError):
            limit = 10
        commands[name] = ["git", "log", f"-{limit}", "--oneline", "--decorate"]
    elif name == "git_show":
        ref = _text(args.get("ref") or "HEAD", "Git ref", 200, required=True)
        if ref.startswith("-"):
            raise ToolError("Git refs must not start with a hyphen.")
        commands[name] = ["git", "show", "--no-ext-diff", "--format=fuller", "--stat", "--patch", ref]
    elif name == "git_branch":
        action = args["action"]
        if action == "list":
            commands[name] = ["git", "branch", "--all", "--no-color"]
        elif action in {"create", "switch"}:
            branch = _text(args.get("name"), "Branch name", 200, required=True)
            if branch.startswith("-"):
                raise ToolError("Branch names must not start with a hyphen.")
            commands[name] = ["git", "switch", "-c", branch] if action == "create" else ["git", "switch", branch]
        else:
            raise ToolError("Branch action must be list, create, or switch.")
    elif name == "git_stage":
        paths = args["paths"]
        if not isinstance(paths, list) or not paths or any(not isinstance(item, str) or not item for item in paths):
            raise ToolError("Provide one or more valid paths to stage.")
        commands[name] = ["git", "add", "--", *paths]
    elif name == "git_commit":
        message = _text(args["message"], "Commit message", 500, required=True)
        commands[name] = ["git", "commit", "-m", message]
    try:
        result = subprocess.run(commands[name], cwd=cwd, text=True, capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ToolError(f"Git command could not complete: {error}") from error
    output = result.stdout or result.stderr or ("Done." if result.returncode == 0 else "Git command failed.")
    return {"exit_code": result.returncode, "output": output[:30_000]}


def _set_record_archived(db, arguments, table, key, archived, updated=False):
    args = _arguments(arguments, {"id"}, {"id"})
    record_id = args["id"]
    if isinstance(record_id, bool) or not isinstance(record_id, int):
        raise ToolError("Record id must be an integer.")
    row = db.execute(f"SELECT * FROM {table} WHERE id=?", (record_id,)).fetchone()
    if row is None:
        raise ToolError(f"{key.replace('_', ' ').title()} not found.")
    if archived and bool(row["archived"]):
        return {key: _row_dict(row), "archived": archived}
    if archived and key == "note" and row["trashed_at"] is not None:
        raise ToolError("Restore the note from trash before archiving it.")
    if not archived and not bool(row["archived"]):
        raise ToolError(f"{key.replace('_', ' ').title()} is not archived.")
    if updated:
        db.execute(
            f"UPDATE {table} SET archived=?,updated_at=? WHERE id=?",
            (int(archived), now_str(), record_id),
        )
    else:
        db.execute(f"UPDATE {table} SET archived=? WHERE id=?", (int(archived), record_id))
    return {
        key: _row_dict(db.execute(
            f"SELECT * FROM {table} WHERE id=?", (record_id,)
        ).fetchone()),
        "archived": archived,
    }


def _archive_task(db, arguments):
    return _set_record_archived(db, arguments, "tasks", "task", True)


def _restore_task(db, arguments):
    return _set_record_archived(db, arguments, "tasks", "task", False)


def _archive_document(db, arguments):
    return _set_record_archived(db, arguments, "documents", "document", True, updated=True)


def _restore_document(db, arguments):
    return _set_record_archived(db, arguments, "documents", "document", False, updated=True)


def _archive_report(db, arguments):
    return _set_record_archived(db, arguments, "research_reports", "report", True)


def _restore_report(db, arguments):
    return _set_record_archived(db, arguments, "research_reports", "report", False)


def _archive_calendar_event(db, arguments):
    return _set_record_archived(db, arguments, "events", "event", True)


def _restore_calendar_event(db, arguments):
    return _set_record_archived(db, arguments, "events", "event", False)


def _archive_project(db, arguments):
    args = _arguments(arguments, {"id"}, {"id"})
    return _update_project(db, {"id": args["id"], "status": "archived"})


def _restore_project(db, arguments):
    args = _arguments(arguments, {"id"}, {"id"})
    return _update_project(db, {"id": args["id"], "status": "active"})


def _archive_experience(db, arguments):
    args = _arguments(arguments, {"id"}, {"id"})
    return _update_experience(db, {"id": args["id"], "archived": True})


def _restore_experience(db, arguments):
    args = _arguments(arguments, {"id"}, {"id"})
    return _update_experience(db, {"id": args["id"], "archived": False})


_ACTION_ENTITIES = {
    "read_note": ("note", "notes", "title", "trashed_at IS NULL"),
    "update_note": ("note", "notes", "title", "trashed_at IS NULL"),
    "archive_note": ("note", "notes", "title", "trashed_at IS NULL"),
    "delete_note": ("note", "notes", "title", "trashed_at IS NULL"),
    "restore_note": ("note", "notes", "title", "trashed_at IS NOT NULL OR archived=1"),
    "read_document": ("document", "documents", "title", "archived=0"),
    "edit_document": ("document", "documents", "title", None),
    "delete_document": ("document", "documents", "title", None),
    "archive_document": ("document", "documents", "title", None),
    "restore_document": ("document", "documents", "title", "archived=1"),
    "update_task": ("task", "tasks", "title", None),
    "delete_task": ("task", "tasks", "title", None),
    "archive_task": ("task", "tasks", "title", None),
    "restore_task": ("task", "tasks", "title", "archived=1"),
    "update_project": ("project", "projects", "name", None),
    "delete_project": ("project", "projects", "name", None),
    "archive_project": ("project", "projects", "name", "status='active'"),
    "restore_project": ("project", "projects", "name", "status='archived'"),
    "update_calendar_event": ("event", "events", "title", None),
    "delete_calendar_event": ("event", "events", "title", None),
    "archive_calendar_event": ("event", "events", "title", None),
    "restore_calendar_event": ("event", "events", "title", "archived=1"),
    "update_report": ("research", "research_reports", "title", None),
    "delete_report": ("research", "research_reports", "title", None),
    "archive_report": ("research", "research_reports", "title", None),
    "restore_report": ("research", "research_reports", "title", "archived=1"),
    "update_experience": ("experience", "experiences", "title", None),
    "delete_experience": ("experience", "experiences", "title", None),
    "archive_experience": ("experience", "experiences", "title", None),
    "restore_experience": ("experience", "experiences", "title", "archived=1"),
    "update_memory": ("memory", "memories", "content", None),
    "archive_memory": ("memory", "memories", "content", None),
    "restore_memory": ("memory", "memories", "content", None),
    "delete_memory": ("memory", "memories", "content", None),
}

_CONTEXT_RESULT_TOOLS = {
    "read_calendar_events", "read_memory", "read_memories", "read_tasks",
    "read_projects", "read_notes", "read_note", "list_documents",
    "read_document", "read_reports", "search_library", "search_workspace",
    "read_experiences", "create_note", "update_note", "create_task",
    "update_task", "create_project", "update_project", "create_calendar_event",
    "update_calendar_event", "create_document", "edit_document",
    "create_report", "update_report", "create_experience", "update_experience",
    "save_memory", "update_memory", "archive_memory", "restore_memory",
    "archive_task", "restore_task", "archive_project", "restore_project",
    "archive_note", "archive_document", "restore_document",
    "archive_calendar_event", "restore_calendar_event", "archive_report",
    "restore_report", "archive_experience", "restore_experience",
}


def _workspace_result_items(tool_name, result):
    if tool_name not in _CONTEXT_RESULT_TOOLS or not isinstance(result, dict):
        return []
    item_types = {
        "events": "event", "memories": "memory", "tasks": "task",
        "projects": "project", "notes": "note", "documents": "document",
        "reports": "research", "experiences": "experience",
    }
    items = []
    if tool_name == "search_library":
        candidates = result.get("results", [])
        for item in candidates if isinstance(candidates, list) else []:
            if isinstance(item, dict) and item.get("type") and item.get("id") is not None:
                items.append({
                    "type": item["type"], "id": item["id"],
                    "title": item.get("title") or item.get("label") or "",
                })
        return items[:100]
    for key, item_type in item_types.items():
        values = result.get(key)
        if isinstance(values, dict):
            values = [values]
        if isinstance(values, list):
            for item in values:
                if not isinstance(item, dict) or item.get("id") is None:
                    continue
                items.append({
                    "type": item_type,
                    "id": item["id"],
                    "title": item.get("title") or item.get("name") or item.get("content") or "",
                })
    for key, item_type in (
        ("event", "event"), ("memory", "memory"), ("task", "task"),
        ("project", "project"), ("note", "note"), ("document", "document"),
        ("report", "research"), ("experience", "experience"),
    ):
        item = result.get(key)
        if isinstance(item, dict) and item.get("id") is not None:
            items.append({
                "type": item_type, "id": item["id"],
                "title": item.get("title") or item.get("name") or item.get("content") or "",
            })
    return items[:100]


def remember_workspace_context(db, conversation_id, items):
    """Persist the latest database-backed result set for follow-up references."""
    safe_items = [
        {"type": item["type"], "id": int(item["id"]), "title": str(item.get("title") or "")[:240]}
        for item in items
        if isinstance(item, dict)
        and isinstance(item.get("type"), str)
        and isinstance(item.get("id"), int)
        and not isinstance(item.get("id"), bool)
    ][:20]
    db.execute(
        """INSERT INTO conversation_workspace_context(conversation_id,items_json,updated_at)
           VALUES(?,?,?) ON CONFLICT(conversation_id) DO UPDATE SET
           items_json=excluded.items_json,updated_at=excluded.updated_at""",
        (conversation_id, json.dumps(safe_items, ensure_ascii=False), now_str()),
    )
    db.commit()


def remember_tool_result(db, conversation_id, tool_name, result):
    if tool_name not in _CONTEXT_RESULT_TOOLS:
        return None
    if isinstance(result, dict):
        error = result.get("error", None)
        # Treat only a non-empty, non-None error as a failure so successful
        # results that include an "error" key set to null are not skipped.
        if error not in (None, False, ""):
            return None
        if result.get("ok") is False or result.get("success") is False:
            return None
    items = _workspace_result_items(tool_name, result)
    remember_workspace_context(db, conversation_id, items)
    return items


def load_workspace_context(db, conversation_id):
    row = db.execute(
        "SELECT items_json FROM conversation_workspace_context WHERE conversation_id=?",
        (conversation_id,),
    ).fetchone()
    if row is None:
        return []
    try:
        value = json.loads(row["items_json"])
    except (TypeError, json.JSONDecodeError):
        return []
    return value if isinstance(value, list) else []


def _resolve_action_reference(db, name, arguments, context_items, user_text):
    target = _ACTION_ENTITIES.get(name)
    if not target:
        return arguments
    item_type, table, label_column, condition = target
    args = dict(arguments) if isinstance(arguments, dict) else arguments
    if not isinstance(args, dict):
        return arguments
    if name == "read_document" and args.get("include_archived") is True:
        condition = None
    has_id = "id" in args

    selector_key = next(
        (key for key in ("target", "target_title", "record_title", "query") if key in args),
        None,
    ) if isinstance(args, dict) else None
    if (
        not has_id and isinstance(args, dict)
        and name in {"delete_project", "archive_project", "restore_project"}
        and "name" in args
    ):
        selector_key = "name"
    if name in {"read_note", "restore_note"} and not has_id and isinstance(args, dict) and "title" in args:
        selector_key = "title"
    if name == "read_document" and not has_id and isinstance(args, dict) and "title" in args:
        selector_key = "title"
    if (
        name.startswith(("delete_", "archive_", "restore_"))
        and not has_id
        and isinstance(args, dict)
        and "title" in args
    ):
        selector_key = "title"

    if not has_id and selector_key:
        selector = _text(args[selector_key], "Record reference", 500, required=True)
        sql = f"SELECT id,{label_column} AS label FROM {table} WHERE lower({label_column})=lower(?)"
        params = [selector]
        if condition:
            sql += f" AND ({condition})"
        rows = db.execute(sql + " ORDER BY id DESC LIMIT 10", params).fetchall()
        if not rows:
            sql = f"SELECT id,{label_column} AS label FROM {table} WHERE lower({label_column}) LIKE lower(?)"
            params = [f"%{selector}%"]
            if condition:
                sql += f" AND ({condition})"
            rows = db.execute(sql + " ORDER BY id DESC LIMIT 10", params).fetchall()
        if len(rows) != 1:
            if len(rows) > 1:
                matches = "; ".join(f"{row['label']} (id {row['id']})" for row in rows[:5])
                raise ToolError(f"Several records match that reference: {matches}. Which one do you mean?")
            raise ToolError(f"No {item_type} matches that reference.")
        args["id"] = rows[0]["id"]
        del args[selector_key]

    if not has_id and "id" not in args:
        if not isinstance(context_items, list):
            context_items = []
        ordinal = re.search(
            r"\b(first|1st|second|2nd|third|3rd|fourth|4th|fifth|5th|last)\b",
            (user_text or "").casefold(),
        )
        selected = None
        typed = [item for item in context_items if item.get("type") == item_type]
        if ordinal:
            positions = {
                "first": 0, "1st": 0, "second": 1, "2nd": 1, "third": 2,
                "3rd": 2, "fourth": 3, "4th": 3, "fifth": 4, "5th": 4,
            }
            position = len(typed) - 1 if ordinal.group(1) == "last" else positions[ordinal.group(1)]
            if 0 <= position < len(typed):
                selected = typed[position]
            else:
                raise ToolError(f"No {item_type} matches that position in the recent results.")
        elif re.search(r"\b(?:it|that|this|one|them|those)\b", (user_text or "").casefold()):
            if len(typed) == 1:
                selected = typed[0]
            elif len(typed) > 1:
                raise ToolError(f"Several {item_type} records are in the recent results. Which one do you mean?")
        if selected is not None:
            if selected.get("type") != item_type:
                raise ToolError(f"The referenced item is a {selected.get('type')}, not a {item_type}.")
            args["id"] = selected.get("id")
    if "id" in args:
        # The model may send an id together with a title/target selector. Once
        # the record is known, drop selector keys that the handler would reject
        # as unsupported arguments.
        for key in ("target", "target_title", "record_title", "query"):
            args.pop(key, None)
        title_is_field = name in {
            "update_note", "edit_document", "update_report", "update_task",
            "update_calendar_event", "update_experience",
        }
        if not title_is_field:
            args.pop("title", None)
        if name in {"delete_project", "archive_project", "restore_project"}:
            args.pop("name", None)
    return args


_TOOL_HANDLERS = {
    "list_documents": _list_documents,
    "create_task": _create_task,
    "read_tasks": _read_tasks,
    "update_task": _update_task,
    "delete_task": _delete_task,
    "archive_task": _archive_task,
    "restore_task": _restore_task,
    "read_projects": _read_projects,
    "create_project": _create_project,
    "update_project": _update_project,
    "delete_project": _delete_project,
    "archive_project": _archive_project,
    "restore_project": _restore_project,
    "read_settings": _read_settings,
    "update_settings": _update_settings,
    "read_reports": _read_reports,
    "search_library": _search_library,
    "create_report": _create_report,
    "update_report": _update_report,
    "delete_report": _delete_report,
    "archive_report": _archive_report,
    "restore_report": _restore_report,
    "web_search": _web_search,
    "fetch_webpage": _fetch_webpage,
    "read_local_file": _read_local_file,
    "create_local_file": _create_local_file,
    "list_directory": _list_directory,
    "find_files": _find_files,
    "search_files": _search_project_files,
    "read_file": _read_project_file,
    "write_file": _write_project_file,
    "edit_file": _edit_project_file,
    "run_command": _run_project_command,
    "git_status": lambda db, args, root: _run_project_git(db, "git_status", args, root),
    "git_diff": lambda db, args, root: _run_project_git(db, "git_diff", args, root),
    "git_log": lambda db, args, root: _run_project_git(db, "git_log", args, root),
    "git_show": lambda db, args, root: _run_project_git(db, "git_show", args, root),
    "git_branch": lambda db, args, root: _run_project_git(db, "git_branch", args, root),
    "git_stage": lambda db, args, root: _run_project_git(db, "git_stage", args, root),
    "git_commit": lambda db, args, root: _run_project_git(db, "git_commit", args, root),
    "search_workspace": _search_workspace,
    "read_document": _read_document,
    "create_document": _create_document,
    "edit_document": _edit_document,
    "delete_document": _delete_document,
    "archive_document": _archive_document,
    "restore_document": _restore_document,
    "read_calendar_events": _read_calendar_events,
    "create_calendar_event": _create_calendar_event,
    "update_calendar_event": _update_calendar_event,
    "delete_calendar_event": _delete_calendar_event,
    "archive_calendar_event": _archive_calendar_event,
    "restore_calendar_event": _restore_calendar_event,
    "read_memory": _read_memory,
    "read_memories": _read_memories,
    "save_memory": _save_memory,
    "update_memory": _update_memory,
    "archive_memory": _archive_memory,
    "restore_memory": _restore_memory,
    "delete_memory": _delete_memory,
    "read_notes": _read_notes,
    "read_note": _read_note,
    "create_note": _create_note,
    "update_note": _update_note,
    "delete_note": _delete_note,
    "archive_note": _archive_note,
    "restore_note": _restore_note,
    "read_experiences": _read_experiences,
    "read_learning_history": _read_learning_history,
    "create_experience": _create_experience,
    "update_experience": _update_experience,
    "delete_experience": _delete_experience,
    "archive_experience": _archive_experience,
    "restore_experience": _restore_experience,
}


_SCHEDULED_TASK_ARGUMENTS = {
    "read_scheduled_tasks": ({"query", "state", "limit"}, ()),
    "read_scheduled_task_runs": ({"id", "target", "query", "limit"}, ()),
    "create_scheduled_task": (
        {"title", "instruction", "schedule_type", "schedule", "timezone"},
        ("title", "instruction", "schedule_type", "schedule"),
    ),
    "update_scheduled_task": (
        {"id", "target", "query", "title", "instruction", "schedule_type", "schedule", "timezone"},
        (),
    ),
    "pause_scheduled_task": ({"id", "target", "query"}, ()),
    "resume_scheduled_task": ({"id", "target", "query"}, ()),
    "run_scheduled_task_now": ({"id", "target", "query"}, ()),
    "cancel_scheduled_task_run": ({"id", "target", "query"}, ()),
    "retry_scheduled_task_run": ({"run_id", "id", "target", "query"}, ("run_id",)),
    "delete_scheduled_task": ({"id", "target", "query"}, ()),
}


def _resolve_scheduled_task(arguments, database_path):
    from . import task_scheduler

    raw_id = arguments.get("id")
    if raw_id is not None:
        if isinstance(raw_id, bool):
            raise ToolError("Task id must be a number.")
        try:
            task = task_scheduler.get_task(database_path, int(raw_id))
        except (TypeError, ValueError) as error:
            raise ToolError("Task id must be a number.") from error
        if task is None:
            raise ToolError("Scheduled task not found.")
        return task
    target = str(arguments.get("target") or arguments.get("query") or "").strip().casefold()
    if not target:
        raise ToolError("Specify a task title or id.")
    matches = [
        task for task in task_scheduler.list_tasks(database_path)
        if target in task["title"].casefold()
    ]
    if len(matches) > 1:
        raise ToolError("More than one task matches; use its full title.")
    if not matches:
        raise ToolError(f"No scheduled task matches “{target}”.")
    return matches[0]


def _execute_scheduled_task_engine(tool_name, arguments, database_path):
    from . import task_scheduler

    allowed, required = _SCHEDULED_TASK_ARGUMENTS[tool_name]
    args = _arguments(arguments, allowed, required)
    try:
        if tool_name == "read_scheduled_tasks":
            query = _text(args.get("query", ""), "Search query", 200).casefold()
            state = _text(args.get("state", ""), "Task state", 40).casefold()
            tasks = task_scheduler.list_tasks(database_path)
            if state:
                tasks = [
                    task for task in tasks
                    if task["state"] == state or task["current_run_status"] == state
                ]
            if query:
                tasks = [
                    task for task in tasks
                    if query in task["title"].casefold()
                    or query in task["instruction"].casefold()
                ]
            return {"tasks": tasks[: _limit(args, "limit", 20, 100)]}

        if tool_name == "create_scheduled_task":
            task = task_scheduler.create_task(
                database_path,
                args.get("title"),
                args.get("instruction"),
                args.get("schedule_type"),
                args.get("schedule"),
                args.get("timezone") or task_scheduler.DEFAULT_TIMEZONE,
            )
            return {"task": task}

        if tool_name == "update_scheduled_task" and not any(
            key in args
            for key in ("title", "instruction", "schedule_type", "schedule", "timezone")
        ):
            raise ToolError("Provide at least one task field to update.")

        task = _resolve_scheduled_task(args, database_path)
        task_id = task["id"]
        if tool_name == "read_scheduled_task_runs":
            return {
                "task": task,
                "runs": task_scheduler.list_runs(
                    database_path, task_id, _limit(args, "limit", 20, 100)
                ),
            }
        if tool_name == "update_scheduled_task":
            values = {
                key: args[key]
                for key in ("title", "instruction", "schedule_type", "schedule", "timezone")
                if key in args
            }
            return {"task": task_scheduler.update_task(database_path, task_id, values)}
        if tool_name == "pause_scheduled_task":
            return {"task": task_scheduler.set_task_state(database_path, task_id, "paused")}
        if tool_name == "resume_scheduled_task":
            return {"task": task_scheduler.set_task_state(database_path, task_id, "active")}
        if tool_name == "run_scheduled_task_now":
            return {
                "task": task,
                "run": task_scheduler.run_now(database_path, task_id),
            }
        if tool_name == "cancel_scheduled_task_run":
            updated = task_scheduler.cancel_current_run(database_path, task_id)
            if updated is None:
                raise ToolError("This task has no active run to cancel.")
            return {"task": updated}
        if tool_name == "delete_scheduled_task":
            deleted = task_scheduler.delete_task(database_path, task_id)
            if not deleted:
                raise ToolError("Scheduled task not found.")
            return {"deleted": True, "title": task["title"]}
        if tool_name == "retry_scheduled_task_run":
            run_id = args["run_id"]
            if isinstance(run_id, bool):
                raise ToolError("Run id must be an integer.")
            try:
                run_id = int(run_id)
            except (TypeError, ValueError) as error:
                raise ToolError("Run id must be an integer.") from error
            updated = task_scheduler.retry_run(database_path, task_id, run_id)
            if updated is None:
                raise ToolError("Task run not found.")
            return {"task": updated, "run": task_scheduler.get_run(database_path, task_id, run_id)}
    except ToolError:
        raise
    except (ValueError, TypeError, KeyError) as error:
        raise ToolError(str(error)) from error
    raise ToolError("Scheduled-task tool is unavailable.")


def _normalize_tool_name(raw_name):
    normalized = re.sub(r"[\s-]+", "_", (raw_name or "").strip().lower())
    aliases = {
        "search_web": "web_search",
        "search_notes": "read_notes",
        "find_notes": "read_notes",
        "list_notes": "read_notes",
        "get_note": "read_note",
        "add_note": "create_note",
        "edit_note": "update_note",
        "trash_note": "delete_note",
        "remove_note": "delete_note",
        "untrash_note": "restore_note",
        "list_experiences": "read_experiences",
        "search_experiences": "read_experiences",
        "read_evolution": "read_experiences",
        "evolution_history": "read_learning_history",
        "list_events": "read_calendar_events",
        "get_events": "read_calendar_events",
        "list_calendar_events": "read_calendar_events",
        "get_calendar_events": "read_calendar_events",
        "create_event": "create_calendar_event",
        "add_event": "create_calendar_event",
        "add_calendar_event": "create_calendar_event",
        "update_event": "update_calendar_event",
        "edit_event": "update_calendar_event",
        "delete_event": "delete_calendar_event",
        "remove_event": "delete_calendar_event",
        "read_calendar": "read_calendar_events",
        "read_events": "read_calendar_events",
        "archive_event": "archive_calendar_event",
        "restore_event": "restore_calendar_event",
        "list_memories": "read_memories",
        "search_memories": "read_memories",
        "edit_memory": "update_memory",
        "forget_memory": "delete_memory",
        "deactivate_memory": "archive_memory",
        "activate_memory": "restore_memory",
    }
    if normalized in aliases:
        normalized = aliases[normalized]
    if normalized in _TOOL_HANDLERS:
        return normalized
    # Handle concatenated/lowercased names like "readcalendarevents".
    squashed = normalized.replace("_", "")
    for name in _TOOL_HANDLERS:
        if name.replace("_", "") == squashed:
            return name
    for alias, name in aliases.items():
        if alias.replace("_", "") == squashed:
            return name
    return normalized


def parse_tool_call(text, fallback_query=None, allowed_names=None):
    """Parse a structured tool call, including common small-model variants."""
    candidate = (text or "").strip()
    known_names = set(_TOOL_HANDLERS)
    known_names.update(
        name for name in (allowed_names or ()) if isinstance(name, str)
    )

    def normalize_allowed_name(raw_name):
        normalized = _normalize_tool_name(raw_name)
        if normalized in known_names:
            return normalized
        compact = normalized.replace("_", "").casefold()
        return next(
            (name for name in known_names if name.replace("_", "").casefold() == compact),
            None,
        )

    function_match = re.search(
        r"<function\s+name\s*=\s*([\"'])([^\"']+)\1\s*(?:>([\s\S]*?)</function\s*>|/\s*>)",
        candidate,
        re.IGNORECASE,
    )
    def _parse_function_args(body):
        def norm_key(key):
            key = key.lower().replace("-", "_")
            aliases = {
                "datefrom": "date_from", "dateto": "date_to",
                "starttime": "start_time", "endtime": "end_time",
                "duedate": "due_date", "duetime": "due_time",
                "maxresults": "max_results", "projectid": "project_id",
            }
            return aliases.get(key.replace("_", ""), key)

        args = {
            norm_key(match.group(1)): (match.group(2) or "").strip()
            for match in re.finditer(r"<(?:param|parameter|arg)\s+name\s*=\s*[\"']?([A-Za-z0-9_-]+)[\"']?\s*>([\s\S]*?)</(?:param|parameter|arg)\s*>", body, re.IGNORECASE)
        }
        if args:
            return args
        # Fallback: name="value" pairs, but ignore the function's own name= attribute.
        return {
            norm_key(match.group(1)): match.group(3)
            for match in re.finditer(r"([A-Za-z_][A-Za-z0-9_-]*)\s*=\s*([\"'])(.*?)\2", body, re.DOTALL)
            if match.group(1).lower() != "name"
        }

    if not function_match:
        # Also accept <function=name>...</function> / unquoted variants.
        function_match = re.search(
            r"<function\s+name\s*=\s*([A-Za-z0-9_.-]+)\s*(?:>([\s\S]*?)</function\s*>|/\s*>)",
            candidate,
            re.IGNORECASE,
        )
        if function_match:
            raw_name = normalize_allowed_name(function_match.group(1))
            arguments = _parse_function_args(function_match.group(2) or "")
            if raw_name:
                return raw_name, arguments
    if function_match and function_match.lastindex >= 3:
        raw_name = normalize_allowed_name(function_match.group(2))
        arguments = _parse_function_args(function_match.group(3) or "")
        if raw_name:
            return raw_name, arguments
    if candidate.startswith("```") and candidate.endswith("```"):
        lines = candidate.splitlines()
        if len(lines) >= 3 and lines[0].strip().lower() in ("```", "```json") and lines[-1].strip() == "```":
            candidate = "\n".join(lines[1:-1]).strip()
    try:
        payload = json.loads(candidate)
    except (TypeError, ValueError):
        payload = None

    # Small local models often add a short explanation before or after the
    # JSON object, even when prompted to return JSON only. Recover the first
    # recognizable object while still validating the tool name below.
    if payload is None and candidate:
        decoder = json.JSONDecoder()
        for position, character in enumerate(candidate):
            if character != "{":
                continue
            try:
                item, _ = decoder.raw_decode(candidate, position)
            except ValueError:
                continue
            has_name = isinstance(item, dict) and any(
                key in item for key in ("ultron_tool", "ultrontool", "tool", "tool_name")
            )
            has_arguments = isinstance(item, dict) and any(
                key in item for key in ("arguments", "parameters", "args", "input", "function_call", "tool_call", "call")
            )
            if has_name and (has_arguments or len(item) > 1):
                payload = item
                break

    # Some models concatenate a tool label and its arguments as separate JSON
    # objects, sometimes with a misspelled envelope key. Accept only known
    # read-only search tools and query arguments in this compatibility path.
    if payload is None and candidate:
        decoder = json.JSONDecoder()
        objects = []
        position = 0
        while position < len(candidate):
            while position < len(candidate) and candidate[position].isspace():
                position += 1
            if position >= len(candidate):
                break
            try:
                item, end = decoder.raw_decode(candidate, position)
            except ValueError:
                objects = []
                break
            if not isinstance(item, dict):
                objects = []
                break
            objects.append(item)
            position = end

        if len(objects) >= 2:
            calls = []
            for index in range(len(objects) - 1):
                envelope = objects[index]
                raw_name = envelope.get("ultron_tool", envelope.get("ultrontool"))
                if not isinstance(raw_name, str):
                    continue
                normalized = raw_name.lower().replace("_", "")
                names = {
                    "searchworkspace": "search_workspace",
                    "searchweb": "web_search",
                    "websearch": "web_search",
                }
                name = names.get(normalized)
                arguments = objects[index + 1]
                if name is None and normalized in {item.replace("_", "") for item in _TOOL_HANDLERS}:
                    name = next(item for item in _TOOL_HANDLERS if item.replace("_", "") == normalized)
                    if isinstance(arguments, dict) and arguments:
                        return name, arguments
                if name and set(arguments) == {"query"} and isinstance(arguments["query"], str):
                    query = arguments["query"].strip()
                    if query:
                        calls.append((name, query))
            if calls:
                name = calls[0][0]
                queries = list(dict.fromkeys(query for call_name, query in calls if call_name == name))
                return name, {"query": "; ".join(queries)}

    # Small local models sometimes emit repeated one-field tool labels instead
    # of the documented envelope. Recover only that narrow, search-only shape.
    if payload is None and fallback_query and candidate:
        labels = []
        for line in candidate.splitlines():
            try:
                item = json.loads(line.strip())
            except (TypeError, ValueError):
                labels = []
                break
            if not isinstance(item, dict) or set(item) != {"ultron_tool"}:
                labels = []
                break
            labels.append(item.get("ultron_tool"))
        known_search_labels = {"web_search", "search_web", "search_workspace"}
        if labels and all(label in known_search_labels for label in labels):
            name = "web_search" if any(label in {"web_search", "search_web"} for label in labels) else "search_workspace"
            return name, {"query": fallback_query.strip()}

    if (
        isinstance(payload, dict)
        and set(payload) == {"ultron_tool"}
        and fallback_query
        and payload["ultron_tool"] in {"web_search", "search_web", "search_workspace"}
    ):
        name = "search_workspace" if payload["ultron_tool"] == "search_workspace" else "web_search"
        return name, {"query": fallback_query.strip()}

    if isinstance(payload, dict):
        for wrapper_key in ("function_call", "tool_call", "call"):
            if isinstance(payload.get(wrapper_key), dict):
                payload = payload[wrapper_key]
                break
    if not isinstance(payload, dict):
        return None
    raw_name = next(
        (payload[key] for key in ("ultron_tool", "ultrontool", "tool_name", "tool", "name") if key in payload),
        None,
    )
    if not isinstance(raw_name, str):
        return None
    name = normalize_allowed_name(raw_name)
    if not name:
        return None
    argument_key = next((key for key in ("arguments", "parameters", "args", "input") if key in payload), None)
    if argument_key is not None:
        arguments = payload[argument_key]
    else:
        name_keys = {"ultron_tool", "ultrontool", "tool_name", "tool", "name"}
        arguments = {key: value for key, value in payload.items() if key not in name_keys}
    if name in {"web_search", "search_workspace"} and arguments == {} and fallback_query:
        return name, {"query": fallback_query.strip()}
    if not isinstance(name, str) or name not in known_names:
        return None
    if not isinstance(arguments, dict):
        return None
    return name, arguments


def execute_tool(
    database_path, name, arguments, workspace_root=None,
    context_items=None, user_text="",
):
    """Run one allow-listed workspace tool through the shared engine.

    Every tool gets the same argument check, reference resolution, transaction
    handling, retry rule for read-only calls, and error reporting. Unknown or
    unsafe arguments never reach a handler, and a failed call never leaves a
    partial database change.
    """
    if not isinstance(name, str) or not name:
        raise ToolError("Unknown workspace tool.")
    scheduled = name in SCHEDULED_TASK_TOOLS
    handler = None if scheduled else _TOOL_HANDLERS.get(name)
    if not scheduled and handler is None:
        raise ToolError("Unknown workspace tool.")
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        raise ToolError("Tool arguments must be a JSON object.")
    attempts = _MAX_SQLITE_ATTEMPTS if name in READ_ONLY_TOOLS else 1
    for attempt in range(attempts):
        connection = None
        try:
            if scheduled:
                return _execute_scheduled_task_engine(name, arguments, database_path)
            connection = sqlite3.connect(database_path, timeout=15)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA busy_timeout = 15000")
            arguments = _resolve_action_reference(
                connection, name, arguments, context_items, user_text
            )
            if not isinstance(arguments, dict):
                raise ToolError("Tool arguments must be a JSON object.")
            if name in FILESYSTEM_TOOLS:
                result = handler(connection, arguments, workspace_root)
            else:
                result = handler(connection, arguments)
            connection.commit()
            if name == "update_settings":
                from ..helpers import clear_settings_cache
                clear_settings_cache()
            return result
        except ToolError:
            if connection is not None:
                connection.rollback()
            raise
        except sqlite3.OperationalError as error:
            if connection is not None:
                connection.rollback()
            message = str(error).lower()
            if attempt + 1 < attempts and ("locked" in message or "busy" in message):
                time.sleep(0.1)
                continue
            raise ToolError("The workspace database could not complete that action.") from error
        except sqlite3.Error as error:
            if connection is not None:
                connection.rollback()
            raise ToolError("The workspace database could not complete that action.") from error
        except Exception as error:
            if connection is not None:
                connection.rollback()
            logger.exception("Workspace tool %s failed unexpectedly", name)
            raise ToolError(
                "The workspace tool failed unexpectedly. No change was confirmed."
            ) from error
        finally:
            if connection is not None:
                connection.close()


def compact_tool_result(result):
    """Keep tool output bounded before including it in a model prompt."""
    serialized = json.dumps(result, ensure_ascii=False)
    if len(serialized) <= MAX_TOOL_RESULT_LENGTH:
        return serialized
    return json.dumps(
        {"truncated": True, "preview": serialized[: MAX_TOOL_RESULT_LENGTH - 100]},
        ensure_ascii=False,
    )
