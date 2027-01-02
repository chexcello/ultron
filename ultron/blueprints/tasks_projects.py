"""Task and project workspace pages and APIs."""

import re
from datetime import datetime
from zoneinfo import ZoneInfo

from flask import Blueprint, abort, current_app, jsonify, redirect, render_template, request, url_for

from ..db import get_db
from ..helpers import now_str
from ..services import task_scheduler

bp = Blueprint("tasks_projects", __name__)


@bp.get("/tasks")
def tasks_page():
    return render_template(
        "scheduled_tasks.html", page="tasks", page_title="Tasks",
        scheduled_tasks=task_scheduler.list_tasks(current_app.config["DATABASE"]),
        today_value=datetime.now(ZoneInfo("Asia/Jakarta")).date().isoformat(),
    )


@bp.get("/tasks/<int:task_id>/runs/<int:run_id>/document")
def open_task_run_document(task_id, run_id):
    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    run = db.execute(
        """SELECT r.id,r.status,r.result,t.title
           FROM scheduled_task_runs r
           JOIN scheduled_tasks t ON t.id=r.task_id
           WHERE r.task_id=? AND r.id=?""",
        (task_id, run_id),
    ).fetchone()
    if run is None:
        db.rollback()
        abort(404)
    if run["status"] != "completed":
        db.commit()
        return redirect(url_for("tasks_projects.tasks_page", task=task_id, run=run_id))

    result = run["result"] or ""
    document_match = re.search(r"Saved to Documents as document #(\d+)", result)
    if document_match:
        document = db.execute(
            "SELECT id FROM documents WHERE id=?", (int(document_match.group(1)),)
        ).fetchone()
        if document:
            db.commit()
            return redirect(url_for("documents.editor", doc=document["id"]))

    report_match = re.search(r"Saved to Research as report #(\d+)", result)
    content = re.sub(
        r"\n\nSaved to (?:Research as report|Documents as document) #\d+\.?$",
        "", result,
    )
    if report_match:
        report = db.execute(
            "SELECT content FROM research_reports WHERE id=?",
            (int(report_match.group(1)),),
        ).fetchone()
        if report:
            content = report["content"]

    if not content.strip():
        db.rollback()
        abort(404)
    cursor = db.execute(
        "INSERT INTO documents(title,content,created_at,updated_at) VALUES(?,?,?,?)",
        (
            f"{run['title']} — {datetime.now().strftime('%Y-%m-%d')} (run {run_id})",
            content,
            now_str(),
            now_str(),
        ),
    )
    document_id = cursor.lastrowid
    db.execute(
        "UPDATE scheduled_task_runs SET result=? WHERE id=?",
        (f"{content}\n\nSaved to Documents as document #{document_id}.", run_id),
    )
    db.commit()
    return redirect(url_for("documents.editor", doc=document_id))


@bp.get("/projects")
def projects_page():
    rows = get_db().execute("SELECT * FROM projects ORDER BY status, updated_at DESC").fetchall()
    return render_template("workspace_list.html", page="projects", page_title="Projects", items=rows)


@bp.get("/api/tasks")
def list_tasks():
    db = get_db()
    query, params = "SELECT * FROM tasks", []
    if request.args.get("include_archived") != "1":
        query += " WHERE archived=0"
    status = request.args.get("status")
    if status in ("pending", "completed"):
        query += " AND status=?" if " WHERE " in query else " WHERE status=?"
        params.append(status)
    query += " ORDER BY CASE status WHEN 'pending' THEN 0 ELSE 1 END, due_date, due_time, id DESC"
    return jsonify(tasks=[dict(row) for row in db.execute(query, params).fetchall()])


def _task_payload(data, current=None):
    current = dict(current or {})
    title = str(data.get("title", current.get("title", ""))).strip()
    if not title or len(title) > 240:
        raise ValueError("Task title is required and must be at most 240 characters.")
    due_date = data.get("due_date", current.get("due_date")) or None
    if due_date:
        datetime.strptime(due_date, "%Y-%m-%d")
    due_time = data.get("due_time", current.get("due_time")) or None
    if due_time:
        datetime.strptime(due_time, "%H:%M")
    priority = data.get("priority", current.get("priority", "normal"))
    if priority not in ("low", "normal", "high"):
        raise ValueError("Choose a valid priority.")
    category = str(data.get("category", current.get("category", "general"))).strip() or "general"
    notes = str(data.get("notes", current.get("notes", ""))).strip()
    project_id = data.get("project_id", current.get("project_id")) or None
    return title, notes, priority, category, due_date, due_time, project_id


@bp.post("/api/tasks")
def create_task():
    db = get_db(); data = request.get_json(silent=True) or {}
    try:
        title, notes, priority, category, due_date, due_time, project_id = _task_payload(data)
    except (ValueError, TypeError):
        return jsonify(error="Invalid task details."), 400
    if project_id and not db.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone():
        return jsonify(error="Project not found."), 404
    cur = db.execute("INSERT INTO tasks(title,notes,priority,category,due_date,due_time,project_id,created_at) VALUES(?,?,?,?,?,?,?,?)", (title, notes, priority, category, due_date, due_time, project_id, now_str()))
    db.commit()
    return jsonify(task=dict(db.execute("SELECT * FROM tasks WHERE id=?", (cur.lastrowid,)).fetchone())), 201


@bp.patch("/api/tasks/<int:item_id>")
def update_task(item_id):
    db = get_db(); row = db.execute("SELECT * FROM tasks WHERE id=?", (item_id,)).fetchone()
    if row is None: return jsonify(error="Task not found."), 404
    data = request.get_json(silent=True) or {}
    if "status" in data and data["status"] not in ("pending", "completed"): return jsonify(error="Invalid status."), 400
    try: fields = _task_payload(data, row)
    except (ValueError, TypeError): return jsonify(error="Invalid task details."), 400
    title, notes, priority, category, due_date, due_time, project_id = fields
    status = data.get("status", row["status"])
    completed_at = now_str() if status == "completed" else None
    db.execute("UPDATE tasks SET title=?,notes=?,priority=?,category=?,due_date=?,due_time=?,project_id=?,status=?,completed_at=? WHERE id=?", (*fields, status, completed_at, item_id)); db.commit()
    return jsonify(task=dict(db.execute("SELECT * FROM tasks WHERE id=?", (item_id,)).fetchone()))


@bp.delete("/api/tasks/<int:item_id>")
def delete_task(item_id):
    db=get_db(); cur=db.execute("DELETE FROM tasks WHERE id=?", (item_id,)); db.commit()
    return (jsonify(ok=True), 200) if cur.rowcount else (jsonify(error="Task not found."), 404)


def _scheduled_task_response(task_id):
    task = task_scheduler.get_task(current_app.config["DATABASE"], task_id)
    if task is None:
        return None
    task["runs"] = task_scheduler.list_runs(current_app.config["DATABASE"], task_id)
    return task


@bp.get("/api/scheduled-tasks")
def list_scheduled_tasks():
    return jsonify(tasks=task_scheduler.list_tasks(current_app.config["DATABASE"]))


@bp.post("/api/scheduled-tasks")
def create_scheduled_task():
    data = request.get_json(silent=True) or {}
    try:
        task = task_scheduler.create_task(
            current_app.config["DATABASE"], data.get("title"), data.get("instruction"),
            data.get("schedule_type"), data.get("schedule"),
            data.get("timezone", task_scheduler.DEFAULT_TIMEZONE),
        )
    except (ValueError, TypeError) as error:
        return jsonify(error=str(error)), 400
    return jsonify(task=task), 201


@bp.get("/api/scheduled-tasks/<int:task_id>")
def get_scheduled_task(task_id):
    task = _scheduled_task_response(task_id)
    if task is None:
        return jsonify(error="Scheduled task not found."), 404
    requested_run = request.args.get("run", type=int)
    if requested_run:
        run = task_scheduler.get_run(current_app.config["DATABASE"], task_id, requested_run)
        if run is None:
            return jsonify(error="Task run not found."), 404
        if all(item["id"] != run["id"] for item in task["runs"]):
            task["runs"].insert(0, run)
    return jsonify(task=task)


@bp.patch("/api/scheduled-tasks/<int:task_id>")
def update_scheduled_task(task_id):
    data = request.get_json(silent=True) or {}
    try:
        task = task_scheduler.update_task(current_app.config["DATABASE"], task_id, data)
    except (ValueError, TypeError) as error:
        return jsonify(error=str(error)), 400
    return (jsonify(task=task), 200) if task else (jsonify(error="Scheduled task not found."), 404)


@bp.post("/api/scheduled-tasks/<int:task_id>/<action>")
def scheduled_task_action(task_id, action):
    database_path = current_app.config["DATABASE"]
    try:
        if action in {"pause", "resume"}:
            task = task_scheduler.set_task_state(
                database_path, task_id, "paused" if action == "pause" else "active"
            )
        elif action == "run-now":
            run = task_scheduler.run_now(database_path, task_id)
            task = _scheduled_task_response(task_id)
            if task is not None:
                task["queued_run"] = run
        elif action == "cancel":
            task = task_scheduler.cancel_current_run(database_path, task_id)
        else:
            return jsonify(error="Unknown scheduled-task action."), 404
    except ValueError as error:
        return jsonify(error=str(error)), 400
    return (jsonify(task=task), 200) if task else (jsonify(error="Scheduled task not found or no run is active."), 404)


@bp.post("/api/scheduled-tasks/<int:task_id>/runs/<int:run_id>/retry")
def retry_scheduled_task(task_id, run_id):
    try:
        task = task_scheduler.retry_run(current_app.config["DATABASE"], task_id, run_id)
    except ValueError as error:
        return jsonify(error=str(error)), 400
    return (jsonify(task=_scheduled_task_response(task_id)), 200) if task else (jsonify(error="Task run not found."), 404)


@bp.delete("/api/scheduled-tasks/<int:task_id>")
def delete_scheduled_task(task_id):
    try:
        deleted = task_scheduler.delete_task(current_app.config["DATABASE"], task_id)
    except ValueError as error:
        return jsonify(error=str(error)), 409
    return (jsonify(ok=True), 200) if deleted else (jsonify(error="Scheduled task not found."), 404)


@bp.get("/api/projects")
def list_projects():
    return jsonify(projects=[dict(row) for row in get_db().execute("SELECT * FROM projects ORDER BY updated_at DESC").fetchall()])


@bp.post("/api/projects")
def create_project():
    db=get_db(); data=request.get_json(silent=True) or {}; name=str(data.get("name", "")).strip()
    if not name or len(name)>160: return jsonify(error="Project name is required and must be at most 160 characters."),400
    deadline=data.get("deadline") or None
    try:
        if deadline: datetime.strptime(deadline,"%Y-%m-%d")
        cur=db.execute("INSERT INTO projects(name,description,notes,deadline,created_at,updated_at) VALUES(?,?,?,?,?,?)",(name,str(data.get("description", ""))[:2000],str(data.get("notes", ""))[:5000],deadline,now_str(),now_str()))
    except ValueError: return jsonify(error="Invalid project deadline."),400
    except Exception: return jsonify(error="A project with that name already exists."),409
    db.commit(); return jsonify(project=dict(db.execute("SELECT * FROM projects WHERE id=?",(cur.lastrowid,)).fetchone())),201


@bp.get("/api/projects/<int:item_id>")
def get_project(item_id):
    db=get_db(); row=db.execute("SELECT * FROM projects WHERE id=?",(item_id,)).fetchone()
    if not row:return jsonify(error="Project not found."),404
    item=dict(row); item["tasks"]=[dict(r) for r in db.execute("SELECT * FROM tasks WHERE project_id=? ORDER BY id DESC",(item_id,)).fetchall()]
    item["documents"]=[dict(r) for r in db.execute("SELECT d.id,d.title FROM project_documents p JOIN documents d ON d.id=p.document_id WHERE p.project_id=?",(item_id,)).fetchall()]
    item["conversations"]=[dict(r) for r in db.execute("SELECT c.id,c.title FROM project_conversations p JOIN conversations c ON c.id=p.conversation_id WHERE p.project_id=?",(item_id,)).fetchall()]
    return jsonify(project=item)


@bp.patch("/api/projects/<int:item_id>")
def update_project(item_id):
    db=get_db(); row=db.execute("SELECT * FROM projects WHERE id=?",(item_id,)).fetchone()
    if not row:return jsonify(error="Project not found."),404
    data=request.get_json(silent=True) or {}; allowed={"name","description","notes","status","deadline"}
    if not data or set(data)-allowed:return jsonify(error="Invalid project fields."),400
    values={key:data.get(key, row[key]) for key in allowed}
    if not str(values["name"]).strip() or values["status"] not in ("active","archived"):return jsonify(error="Invalid project details."),400
    try:
        if values["deadline"]:datetime.strptime(values["deadline"],"%Y-%m-%d")
        db.execute("UPDATE projects SET name=?,description=?,notes=?,status=?,deadline=?,updated_at=? WHERE id=?",(str(values["name"]).strip(),str(values["description"]),str(values["notes"]),values["status"],values["deadline"] or None,now_str(),item_id)); db.commit()
    except Exception:return jsonify(error="Invalid project details or duplicate name."),400
    return jsonify(project=dict(db.execute("SELECT * FROM projects WHERE id=?",(item_id,)).fetchone()))


@bp.delete("/api/projects/<int:item_id>")
def delete_project(item_id):
    db=get_db(); cur=db.execute("DELETE FROM projects WHERE id=?",(item_id,)); db.commit()
    return (jsonify(ok=True),200) if cur.rowcount else (jsonify(error="Project not found."),404)


@bp.post("/api/projects/<int:item_id>/links")
def link_project(item_id):
    db=get_db(); data=request.get_json(silent=True) or {}; kind=data.get("type"); linked_id=data.get("id")
    tables={"document":("project_documents","document_id","documents"),"conversation":("project_conversations","conversation_id","conversations")}
    if kind not in tables or not isinstance(linked_id,int):return jsonify(error="Invalid project link."),400
    table,column,target=tables[kind]
    if not db.execute("SELECT 1 FROM projects WHERE id=?",(item_id,)).fetchone():return jsonify(error="Project not found."),404
    if not db.execute(f"SELECT 1 FROM {target} WHERE id=?",(linked_id,)).fetchone():return jsonify(error="Linked item not found."),404
    db.execute(f"INSERT OR IGNORE INTO {table}(project_id,{column},created_at) VALUES(?,?,?)",(item_id,linked_id,now_str())); db.commit(); return jsonify(ok=True)


@bp.delete("/api/projects/<int:item_id>/links/<kind>/<int:linked_id>")
def unlink_project(item_id,kind,linked_id):
    tables={"document":("project_documents","document_id"),"conversation":("project_conversations","conversation_id")}
    if kind not in tables:return jsonify(error="Invalid project link."),400
    table,column=tables[kind]; db=get_db(); db.execute(f"DELETE FROM {table} WHERE project_id=? AND {column}=?",(item_id,linked_id)); db.commit(); return jsonify(ok=True)
