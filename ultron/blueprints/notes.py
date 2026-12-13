"""Keep-style notes and their local API."""

import json

from flask import Blueprint, jsonify, render_template, request

from ..constants import NOTE_COLORS
from ..db import get_db
from ..helpers import now_str

bp = Blueprint("notes", __name__)

MAX_TITLE_LENGTH = 200
MAX_CONTENT_LENGTH = 10000
MAX_LABELS = 20
MAX_LABEL_LENGTH = 40


def _labels(value):
    if value is None:
        return []
    if isinstance(value, str):
        value = value.split(",")
    if not isinstance(value, list):
        raise ValueError("Labels must be a list or comma-separated text.")
    result = []
    for label in value:
        if not isinstance(label, str):
            raise ValueError("Each label must be text.")
        label = label.strip().lstrip("#")
        if not label:
            continue
        if len(label) > MAX_LABEL_LENGTH:
            raise ValueError(f"Labels must be {MAX_LABEL_LENGTH} characters or fewer.")
        if label.casefold() not in {item.casefold() for item in result}:
            result.append(label)
    if len(result) > MAX_LABELS:
        raise ValueError(f"A note can have up to {MAX_LABELS} labels.")
    return result


def _serialize(row):
    if row is None:
        return None
    note = dict(row)
    try:
        note["labels"] = json.loads(note.get("labels") or "[]")
    except (TypeError, json.JSONDecodeError):
        note["labels"] = []
    return note


def _totals(db):
    return {
        "all": db.execute("SELECT COUNT(*) FROM notes WHERE archived=0 AND trashed_at IS NULL").fetchone()[0],
        "pinned": db.execute("SELECT COUNT(*) FROM notes WHERE pinned=1 AND archived=0 AND trashed_at IS NULL").fetchone()[0],
        "archive": db.execute("SELECT COUNT(*) FROM notes WHERE archived=1 AND trashed_at IS NULL").fetchone()[0],
        "trash": db.execute("SELECT COUNT(*) FROM notes WHERE trashed_at IS NOT NULL").fetchone()[0],
    }


def _payload(data, current=None):
    current = dict(current or {})
    title = data.get("title", current.get("title", ""))
    content = data.get("content", current.get("content", ""))
    color = data.get("color", current.get("color", "default"))
    labels = data.get("labels", current.get("labels", "[]"))
    if isinstance(labels, str) and labels.startswith("["):
        try:
            labels = json.loads(labels)
        except json.JSONDecodeError:
            pass
    if not isinstance(title, str) or len(title.strip()) > MAX_TITLE_LENGTH:
        raise ValueError(f"Title must be {MAX_TITLE_LENGTH} characters or fewer.")
    if not isinstance(content, str) or len(content) > MAX_CONTENT_LENGTH:
        raise ValueError(f"Note content must be {MAX_CONTENT_LENGTH} characters or fewer.")
    if color not in NOTE_COLORS:
        raise ValueError("Choose a valid note color.")
    pinned = data.get("pinned", current.get("pinned", 0))
    archived = data.get("archived", current.get("archived", 0))
    if not isinstance(pinned, (bool, int)) or pinned not in (0, 1, False, True):
        raise ValueError("Pinned must be true or false.")
    if not isinstance(archived, (bool, int)) or archived not in (0, 1, False, True):
        raise ValueError("Archived must be true or false.")
    return title.strip(), content, color, _labels(labels), int(pinned), int(archived)


@bp.get("/notes")
def index():
    db = get_db()
    query = (request.args.get("q") or "").strip()[:200]
    view = request.args.get("view", "all")
    if view not in ("all", "pinned", "archive", "trash"):
        view = "all"
    note_id = request.args.get("note", type=int)
    clauses = []
    params = []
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
        + " ORDER BY pinned DESC, updated_at DESC, id DESC",
        params,
    ).fetchall()
    totals = _totals(db)
    return render_template(
        "notes.html", page="notes", page_title="Notes", notes=[_serialize(row) for row in rows],
        query=query, view=view, totals=totals, selected_note=note_id,
    )


@bp.get("/api/notes")
def api_list():
    db = get_db()
    query = (request.args.get("q") or "").strip()[:200]
    view = request.args.get("view", "all")
    if view not in ("all", "pinned", "archive", "trash"):
        return jsonify(error="Invalid note view."), 400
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
        + " ORDER BY pinned DESC, updated_at DESC, id DESC LIMIT 200",
        params,
    ).fetchall()
    return jsonify(notes=[_serialize(row) for row in rows], view=view, query=query, totals=_totals(db))


@bp.post("/api/notes")
def api_create():
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify(error="Note details must be an object."), 400
    try:
        title, content, color, labels, pinned, archived = _payload(data)
    except (ValueError, TypeError) as error:
        return jsonify(error=str(error)), 400
    timestamp = now_str()
    db = get_db()
    cursor = db.execute(
        "INSERT INTO notes(title,content,color,labels,pinned,archived,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
        (title, content, color, json.dumps(labels, ensure_ascii=False), pinned, archived, timestamp, timestamp),
    )
    db.commit()
    return jsonify(note=_serialize(db.execute("SELECT * FROM notes WHERE id=?", (cursor.lastrowid,)).fetchone())), 201


@bp.patch("/api/notes/<int:note_id>")
def api_update(note_id):
    db = get_db()
    row = db.execute("SELECT * FROM notes WHERE id=?", (note_id,)).fetchone()
    if row is None:
        return jsonify(error="Note not found."), 404
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify(error="Note changes must be an object."), 400
    allowed = {"title", "content", "color", "labels", "pinned", "archived"}
    if not data or set(data) - allowed:
        return jsonify(error="Invalid note fields."), 400
    try:
        title, content, color, labels, pinned, archived = _payload(data, row)
    except (ValueError, TypeError) as error:
        return jsonify(error=str(error)), 400
    timestamp = now_str()
    db.execute(
        "UPDATE notes SET title=?,content=?,color=?,labels=?,pinned=?,archived=?,updated_at=? WHERE id=?",
        (title, content, color, json.dumps(labels, ensure_ascii=False), pinned, archived, timestamp, note_id),
    )
    db.commit()
    return jsonify(note=_serialize(db.execute("SELECT * FROM notes WHERE id=?", (note_id,)).fetchone()))


@bp.post("/api/notes/<int:note_id>/restore")
def api_restore(note_id):
    db = get_db()
    row = db.execute("SELECT id FROM notes WHERE id=?", (note_id,)).fetchone()
    if row is None:
        return jsonify(error="Note not found."), 404
    db.execute("UPDATE notes SET trashed_at=NULL,archived=0,updated_at=? WHERE id=?", (now_str(), note_id))
    db.commit()
    return jsonify(note=_serialize(db.execute("SELECT * FROM notes WHERE id=?", (note_id,)).fetchone()))


@bp.delete("/api/notes/<int:note_id>")
def api_delete(note_id):
    db = get_db()
    permanent = request.args.get("permanent") == "1"
    if permanent:
        cursor = db.execute("DELETE FROM notes WHERE id=? AND trashed_at IS NOT NULL", (note_id,))
    else:
        timestamp = now_str()
        cursor = db.execute(
            "UPDATE notes SET trashed_at=?,archived=0,pinned=0,updated_at=? WHERE id=? AND trashed_at IS NULL",
            (timestamp, timestamp, note_id),
        )
    if not cursor.rowcount:
        db.rollback()
        return jsonify(error="Note not found."), 404
    db.commit()
    return jsonify(ok=True, trashed=not permanent)
