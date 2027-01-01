"""Evolution control center: proposals, review, history, and experience library."""

import json

from flask import Blueprint, jsonify, render_template, request

from ..db import get_db
from ..helpers import now_str
from ..services import evolution
from ..services.learning import CATEGORIES, retrieve_experiences

bp = Blueprint("evolution", __name__)


def _proposal_rows(db, where, params=(), limit=100):
    rows = db.execute(
        f"SELECT * FROM evolution_proposals {where} ORDER BY updated_at DESC, id DESC LIMIT ?",
        (*params, limit),
    ).fetchall()
    return [evolution.serialize_proposal(dict(row)) for row in rows]


def _dashboard(db):
    stats = {
        "proposed": db.execute("SELECT COUNT(*) FROM evolution_proposals WHERE status='proposed'").fetchone()[0],
        "completed": db.execute("SELECT COUNT(*) FROM evolution_proposals WHERE status='completed'").fetchone()[0],
        "verified": db.execute("SELECT COUNT(*) FROM evolution_proposals WHERE status='completed' AND verified=1").fetchone()[0],
        "rejected": db.execute("SELECT COUNT(*) FROM evolution_proposals WHERE status='rejected'").fetchone()[0],
        "failed": db.execute("SELECT COUNT(*) FROM evolution_proposals WHERE status='failed'").fetchone()[0],
        "rolled_back": db.execute("SELECT COUNT(*) FROM evolution_proposals WHERE status='rolled_back'").fetchone()[0],
        "experiences": db.execute("SELECT COUNT(*) FROM experiences WHERE archived=0").fetchone()[0],
        "reuses": db.execute("SELECT COALESCE(SUM(successful_uses),0) FROM experiences WHERE archived=0").fetchone()[0],
        "memories": db.execute("SELECT COUNT(*) FROM memories WHERE active=1").fetchone()[0],
        "signals": db.execute("SELECT COUNT(*) FROM evolution_signals").fetchone()[0],
    }
    pending = _proposal_rows(db, "WHERE status='proposed'", limit=100)
    history = _proposal_rows(db, "WHERE status!='proposed'", limit=100)
    logs = [
        dict(row) for row in db.execute(
            "SELECT l.*, p.title AS proposal_title FROM evolution_logs l"
            " LEFT JOIN evolution_proposals p ON p.id=l.proposal_id"
            " ORDER BY l.id DESC LIMIT 30"
        ).fetchall()
    ]
    runs = [
        dict(row) for row in db.execute(
            "SELECT * FROM evolution_runs ORDER BY id DESC LIMIT 10"
        ).fetchall()
    ]
    experiences = [
        dict(row) for row in db.execute(
            "SELECT * FROM experiences ORDER BY archived ASC, last_used_at DESC, id DESC LIMIT 100"
        ).fetchall()
    ]
    learning_history = [
        dict(row) for row in db.execute(
            "SELECT * FROM learning_history ORDER BY id DESC LIMIT 20"
        ).fetchall()
    ]
    return {
        "stats": stats,
        "pending": pending,
        "history": history,
        "logs": logs,
        "runs": runs,
        "experiences": experiences,
        "learning_history": learning_history,
        "last_run": runs[0] if runs else None,
    }


@bp.get("/evolution")
def index():
    db = get_db()
    data = _dashboard(db)
    return render_template(
        "evolution.html",
        page="evolution",
        page_title="Evolution",
        stats=data["stats"],
        pending=data["pending"],
        history=data["history"],
        logs=data["logs"],
        runs=data["runs"],
        last_run=data["last_run"],
        experiences=data["experiences"],
        learning_history=data["learning_history"],
        categories=CATEGORIES,
    )


@bp.post("/api/evolution/analyze")
def api_analyze():
    try:
        result = evolution.analyze(get_db(), trigger="manual", use_model=True)
    except evolution.ProposalError as error:
        return jsonify(ok=False, error=str(error)), 500
    if result.get("status") == "busy":
        return jsonify(ok=False, error=result.get("summary", "An analysis run is already active.")), 409
    result["ok"] = True
    return jsonify(result)


@bp.get("/api/evolution/proposals/<int:proposal_id>")
def api_proposal(proposal_id):
    proposal = evolution.get_proposal(get_db(), proposal_id)
    if proposal is None:
        return jsonify(error="Proposal not found."), 404
    return jsonify(proposal=proposal)


@bp.post("/api/evolution/proposals/<int:proposal_id>/approve")
def api_approve(proposal_id):
    try:
        proposal = evolution.approve_proposal(get_db(), proposal_id)
    except evolution.ProposalError as error:
        return jsonify(error=str(error)), 400
    return jsonify(ok=True, proposal=proposal)


@bp.post("/api/evolution/proposals/<int:proposal_id>/reject")
def api_reject(proposal_id):
    try:
        proposal = evolution.reject_proposal(get_db(), proposal_id)
    except evolution.ProposalError as error:
        return jsonify(error=str(error)), 400
    return jsonify(ok=True, proposal=proposal)


@bp.post("/api/evolution/proposals/<int:proposal_id>/rollback")
def api_rollback(proposal_id):
    try:
        proposal = evolution.rollback_proposal(get_db(), proposal_id)
    except evolution.ProposalError as error:
        return jsonify(error=str(error)), 400
    return jsonify(ok=True, proposal=proposal)


@bp.get("/api/evolution/runs")
def api_runs():
    rows = get_db().execute("SELECT * FROM evolution_runs ORDER BY id DESC LIMIT 20").fetchall()
    return jsonify(runs=[dict(row) for row in rows])


@bp.get("/api/experiences")
def list_experiences():
    db = get_db()
    query = request.args.get("q", "")
    if query:
        rows = retrieve_experiences(db, query, 20)
    else:
        rows = [dict(row) for row in db.execute("SELECT * FROM experiences ORDER BY id DESC LIMIT 100").fetchall()]
        for row in rows:
            row["execution_steps"] = json.loads(row["execution_steps"] or "[]")
            row["tools_used"] = json.loads(row["tools_used"] or "[]")
    return jsonify(experiences=rows)


@bp.post("/api/experiences")
def create_experience():
    data = request.get_json(silent=True) or {}
    title = (data.get("title") or "").strip()
    category = (data.get("category") or "general productivity").strip()
    request_text = (data.get("original_request") or "").strip()
    if not title or not request_text:
        return jsonify(error="Title and original request are required."), 400
    if category not in CATEGORIES:
        return jsonify(error="Invalid category."), 400
    now = now_str()
    cursor = get_db().execute(
        """INSERT INTO experiences(title,category,original_request,task_description,execution_steps,tools_used,successful_methods,parameters,confidence,created_at,updated_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
        (title[:160], category, request_text[:2000], (data.get("task_description") or "")[:2000], json.dumps(data.get("execution_steps") or []), json.dumps(data.get("tools_used") or []), (data.get("successful_methods") or "")[:4000], json.dumps(data.get("parameters") or {}), 0.5, now, now),
    )
    db = get_db()
    db.execute("INSERT INTO learning_history(record_type,title,details,created_at) VALUES('experience_created',?,?,?)", (title[:160], "Manually added experience", now))
    db.commit()
    return jsonify(id=cursor.lastrowid), 201


@bp.patch("/api/experiences/<int:item_id>")
def update_experience(item_id):
    data = request.get_json(silent=True) or {}
    db = get_db()
    row = db.execute("SELECT id FROM experiences WHERE id=?", (item_id,)).fetchone()
    if not row:
        return jsonify(error="Experience not found."), 404
    fields, values = [], []
    allowed = {"title": ("title", 160), "category": ("category", 80), "original_request": ("original_request", 2000), "task_description": ("task_description", 2000), "successful_methods": ("successful_methods", 4000), "mistakes_solutions": ("mistakes_solutions", 4000)}
    for key, (column, maximum) in allowed.items():
        if key in data:
            value = str(data[key]).strip()
            if key == "category" and value not in CATEGORIES:
                return jsonify(error="Invalid category."), 400
            fields.append(f"{column}=?")
            values.append(value[:maximum])
    if "archived" in data:
        fields.append("archived=?")
        values.append(1 if data["archived"] else 0)
    if not fields:
        return jsonify(error="No supported fields supplied."), 400
    fields.append("updated_at=?")
    values.extend([now_str(), item_id])
    db.execute(f"UPDATE experiences SET {','.join(fields)} WHERE id=?", values)
    db.execute("INSERT INTO learning_history(record_type,title,details,created_at) SELECT 'experience_updated',title,'Experience edited',? FROM experiences WHERE id=?", (now_str(), item_id))
    db.commit()
    return jsonify(ok=True)


@bp.delete("/api/experiences/<int:item_id>")
def delete_experience(item_id):
    db = get_db()
    cursor = db.execute("DELETE FROM experiences WHERE id=?", (item_id,))
    if not cursor.rowcount:
        return jsonify(error="Experience not found."), 404
    db.commit()
    return jsonify(ok=True)
