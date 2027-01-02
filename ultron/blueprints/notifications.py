"""In-app notifications for calendar events and scheduled-task runs."""

from datetime import datetime, timedelta, timezone
import re

from flask import Blueprint, jsonify, request

from ..db import get_db
from ..helpers import get_settings, now_str

bp = Blueprint("notifications", __name__)


def _reminder_settings():
    try:
        event_minutes = int(get_settings().get("event_reminder_minutes", "10"))
    except (TypeError, ValueError):
        event_minutes = 10
    return min(max(event_minutes, 0), 120)


def _schedule_due_reminders(db, now):
    event_minutes = _reminder_settings()
    current = now.strftime("%Y-%m-%d %H:%M:%S")
    new_ids = []

    event_floor = (now - timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M:%S")
    event_ceiling = (now + timedelta(minutes=event_minutes + 15)).strftime("%Y-%m-%d %H:%M:%S")
    events = db.execute(
        "SELECT id, title, description, start_at FROM events WHERE start_at >= ? AND start_at <= ? ORDER BY start_at",
        (event_floor, event_ceiling),
    ).fetchall()
    for event in events:
        start = datetime.strptime(event["start_at"], "%Y-%m-%d %H:%M:%S")
        reminder_at = start - timedelta(minutes=event_minutes)
        due_at = reminder_at.strftime("%Y-%m-%d %H:%M:%S")
        if due_at > current:
            continue
        cursor = db.execute(
            """INSERT OR IGNORE INTO notifications
               (source_type, source_id, schedule_key, title, message, due_at, created_at)
               VALUES ('event', ?, ?, ?, ?, ?, ?)""",
            (
                event["id"], event["start_at"], "Upcoming calendar event",
                event["title"] + (f" · {event['description']}" if event["description"] else ""),
                due_at, current,
            ),
        )
        if cursor.rowcount:
            new_ids.append(cursor.lastrowid)

    db.commit()
    return new_ids


def _notification_dict(row, full_result=False):
    item = dict(row)
    task_result = item.pop("task_result", "") or ""
    if item["source_type"] == "task":
        item["task_title"] = item.pop("task_title", "") or ""
        summary = re.sub(
            r"\n\nSaved to (?:Documents as document|Research as report) #\d+\.?$",
            "",
            task_result,
        )
        if summary:
            item["summary"] = (
                summary
                if full_result or len(summary) <= 8000
                else summary[:8000].rsplit("\n", 1)[0] + "\n\n… Open the task in Tasks for the full result."
            )
        item["href"] = f"/?notification={item['id']}"
    else:
        item["href"] = "/calendar?view=day&date=" + item["schedule_key"][:10]
    item["read_url"] = f"/api/notifications/{item['id']}/read"
    return item


@bp.get("/api/notifications")
def api_list():
    db = get_db()
    new_ids = _schedule_due_reminders(db, datetime.now().replace(microsecond=0))
    target_id = request.args.get("notification", type=int)
    rows = db.execute(
        """SELECT n.*,r.result AS task_result,t.title AS task_title
           FROM notifications n
           LEFT JOIN scheduled_task_runs r
             ON n.source_type='task'
            AND r.id=CAST(SUBSTR(n.schedule_key,10) AS INTEGER)
           LEFT JOIN scheduled_tasks t
             ON n.source_type='task' AND t.id=n.source_id
           ORDER BY n.created_at DESC,n.id DESC LIMIT 40"""
    ).fetchall()
    if target_id and all(row["id"] != target_id for row in rows):
        target_row = db.execute(
            """SELECT n.*,r.result AS task_result,t.title AS task_title
               FROM notifications n
               LEFT JOIN scheduled_task_runs r
                 ON n.source_type='task'
                AND r.id=CAST(SUBSTR(n.schedule_key,10) AS INTEGER)
               LEFT JOIN scheduled_tasks t
                 ON n.source_type='task' AND t.id=n.source_id
               WHERE n.id=?""",
            (target_id,),
        ).fetchone()
        if target_row:
            rows.append(target_row)
    by_id = {row["id"]: row for row in rows}
    new_notifications = [
        _notification_dict(by_id[item_id]) for item_id in new_ids if item_id in by_id
    ]
    recent_task_notifications = db.execute(
        """SELECT n.*,r.result AS task_result,t.title AS task_title
           FROM notifications n
           LEFT JOIN scheduled_task_runs r
             ON r.id=CAST(SUBSTR(n.schedule_key,10) AS INTEGER)
           LEFT JOIN scheduled_tasks t ON t.id=n.source_id
           WHERE n.source_type='task' AND n.read_at IS NULL
           ORDER BY n.created_at DESC,n.id DESC LIMIT 20""",
    ).fetchall()
    new_notifications.extend(_notification_dict(row) for row in recent_task_notifications)
    merged = [
        _notification_dict(row, full_result=target_id == row["id"])
        for row in rows
    ]
    merged.sort(key=lambda item: (item["created_at"], item["id"]), reverse=True)
    if target_id:
        target = next((item for item in merged if item["id"] == target_id), None)
        if target:
            merged = [target] + [item for item in merged if item["id"] != target_id][:39]
        else:
            merged = merged[:40]
    else:
        merged = merged[:40]
    unread = db.execute("SELECT COUNT(*) FROM notifications WHERE read_at IS NULL").fetchone()[0]
    return jsonify(
        notifications=merged,
        new=new_notifications,
        unread=unread,
    )


@bp.post("/api/notifications/<int:notification_id>/read")
def api_read(notification_id):
    db = get_db()
    row = db.execute("SELECT id FROM notifications WHERE id = ?", (notification_id,)).fetchone()
    if row is None:
        return jsonify(error="Notification not found."), 404
    db.execute("UPDATE notifications SET read_at = COALESCE(read_at, ?) WHERE id = ?", (now_str(), notification_id))
    db.commit()
    unread = db.execute("SELECT COUNT(*) FROM notifications WHERE read_at IS NULL").fetchone()[0]
    return jsonify(ok=True, unread=unread)


@bp.post("/api/notifications/read-all")
def api_read_all():
    db = get_db()
    db.execute("UPDATE notifications SET read_at = COALESCE(read_at, ?)", (now_str(),))
    db.commit()
    return jsonify(ok=True, unread=0)
