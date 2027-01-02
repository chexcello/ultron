"""Durable scheduled-task definitions, execution, and recovery."""

import json
import re
import sqlite3
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date, datetime, time as wall_time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import ai_models, ollama, web_search, workspace_tools
from ..constants import DEFAULT_NUM_CTX, DEFAULT_SETTINGS, normalize_num_ctx
from ..helpers import get_settings

DEFAULT_TIMEZONE = "Asia/Jakarta"
MAX_ATTEMPTS = 3
MAX_CONCURRENT_RUNS = 2
_WORKER_LOCK = threading.Lock()
_WORKER_STARTED = set()
_MODEL_SLOT = threading.BoundedSemaphore(1)
_WORKER_ID = uuid.uuid4().hex


class TaskCancelled(Exception):
    """Raised when a scheduled run is cancelled by the user."""


@contextmanager
def _database(path):
    connection = sqlite3.connect(path, timeout=15)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 15000")
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _utc_now():
    return datetime.now(timezone.utc)


def _utc_string(value=None, microseconds=False):
    value = value or _utc_now()
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat(
        timespec="microseconds" if microseconds else "seconds"
    )


def _parse_utc(value):
    parsed = datetime.fromisoformat(value)
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)


def _zone(name):
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Choose a valid timezone.")
    try:
        return ZoneInfo(name.strip())
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise ValueError("Choose a valid IANA timezone, such as Asia/Jakarta.") from error


def _wall_clock(day, hour, minute, zone):
    naive = datetime.combine(day, wall_time(hour, minute))
    local = naive.replace(tzinfo=zone, fold=0)
    if local.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None) != naive:
        return None
    return local.astimezone(timezone.utc)


def _normalise_schedule(schedule_type, schedule, timezone_name, now=None):
    if not isinstance(schedule, dict):
        raise ValueError("Schedule details must be an object.")
    zone = _zone(timezone_name)
    now = now or _utc_now()
    allowed = {
        "once": {"date", "time"},
        "daily": {"time"},
        "weekly": {"time", "weekdays"},
        "monthly": {"time", "day"},
        "interval": {"interval_minutes"},
    }
    if not isinstance(schedule_type, str) or schedule_type not in allowed:
        raise ValueError("Choose a one-time, daily, weekly, monthly, or interval schedule.")
    if set(schedule) - allowed[schedule_type]:
        raise ValueError("Schedule contains unsupported fields.")

    if schedule_type == "interval":
        raw_minutes = schedule.get("interval_minutes")
        if isinstance(raw_minutes, bool) or not (
            isinstance(raw_minutes, int)
            or isinstance(raw_minutes, str) and raw_minutes.isdecimal()
        ):
            raise ValueError("Enter an integer interval in minutes.")
        minutes = int(raw_minutes)
        if not 5 <= minutes <= 525600:
            raise ValueError("Intervals must be between 5 minutes and one year.")
        clean = {"interval_minutes": minutes}
    else:
        try:
            hour, minute = (int(part) for part in str(schedule.get("time", "")).split(":"))
            wall_time(hour, minute)
        except (TypeError, ValueError) as error:
            raise ValueError("Enter a valid local time in HH:MM format.") from error
        clean = {"time": f"{hour:02d}:{minute:02d}"}
        if schedule_type == "once":
            try:
                run_date = date.fromisoformat(str(schedule.get("date", "")))
            except ValueError as error:
                raise ValueError("Enter a valid date for the one-time schedule.") from error
            clean["date"] = run_date.isoformat()
            local = _wall_clock(run_date, hour, minute, zone)
            if local is None:
                raise ValueError("That local time does not exist because of a daylight-saving change.")
            if local <= now:
                raise ValueError("Choose a future date and time.")
        elif schedule_type == "weekly":
            weekdays = schedule.get("weekdays")
            if not isinstance(weekdays, list) or not weekdays:
                raise ValueError("Choose at least one weekday.")
            try:
                if any(isinstance(day, bool) for day in weekdays):
                    raise ValueError
                weekdays = sorted(set(int(day) for day in weekdays))
            except (TypeError, ValueError) as error:
                raise ValueError("Choose valid weekdays.") from error
            if any(day < 0 or day > 6 for day in weekdays):
                raise ValueError("Weekdays must be numbered 0 through 6.")
            clean["weekdays"] = weekdays
        elif schedule_type == "monthly":
            try:
                raw_day = schedule.get("day")
                if isinstance(raw_day, bool) or not (
                    isinstance(raw_day, int)
                    or isinstance(raw_day, str) and raw_day.isdecimal()
                ):
                    raise ValueError
                day = int(raw_day)
            except (TypeError, ValueError) as error:
                raise ValueError("Choose a day of the month.") from error
            if not 1 <= day <= 31:
                raise ValueError("The monthly date must be between 1 and 31.")
            clean["day"] = day
    return clean, zone


def next_occurrence(schedule_type, schedule, timezone_name, after):
    """Return the next UTC occurrence strictly after ``after``."""
    zone = _zone(timezone_name)
    after = _parse_utc(after) if isinstance(after, str) else after.astimezone(timezone.utc)
    if schedule_type == "once":
        local_date = date.fromisoformat(schedule["date"])
        hour, minute = map(int, schedule["time"].split(":"))
        candidate = _wall_clock(local_date, hour, minute, zone)
        return candidate if candidate and candidate > after else None
    if schedule_type == "interval":
        return after + timedelta(minutes=schedule["interval_minutes"])

    hour, minute = map(int, schedule["time"].split(":"))
    local_after = after.astimezone(zone)
    for offset in range(0, 367):
        candidate_day = local_after.date() + timedelta(days=offset)
        if schedule_type == "weekly" and candidate_day.weekday() not in schedule["weekdays"]:
            continue
        if schedule_type == "monthly" and candidate_day.day != schedule["day"]:
            continue
        candidate = _wall_clock(candidate_day, hour, minute, zone)
        if candidate and candidate > after:
            return candidate
    raise ValueError("Could not find a valid upcoming schedule time.")


def create_task(database_path, title, instruction, schedule_type, schedule, timezone_name=DEFAULT_TIMEZONE):
    title = str(title or "").strip()
    instruction = str(instruction or "").strip()
    if not title or len(title) > 160:
        raise ValueError("A task title is required (maximum 160 characters).")
    if not instruction or len(instruction) > 4000:
        raise ValueError("Task instructions are required (maximum 4000 characters).")
    timezone_name = str(timezone_name or DEFAULT_TIMEZONE).strip()
    clean, _ = _normalise_schedule(schedule_type, schedule, timezone_name)
    next_run = next_occurrence(schedule_type, clean, timezone_name, _utc_now())
    if next_run is None:
        raise ValueError("Choose a future date and time.")
    now = _utc_string()
    with _database(database_path) as db:
        cursor = db.execute(
            """INSERT INTO scheduled_tasks
               (title, instruction, schedule_type, schedule_json, timezone,
                state, next_run_at, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?)""",
            (title, instruction, schedule_type, json.dumps(clean), timezone_name,
             _utc_string(next_run), now, now),
        )
        task_id = cursor.lastrowid
    return get_task(database_path, task_id)


def _task_dict(row):
    item = dict(row)
    item["schedule"] = json.loads(item.pop("schedule_json"))
    return item


def get_task(database_path, task_id):
    with _database(database_path) as db:
        row = db.execute("SELECT * FROM scheduled_tasks WHERE id=?", (task_id,)).fetchone()
        if row is None:
            return None
        item = _task_dict(row)
        item["latest_run"] = _run_dict(db.execute(
            "SELECT * FROM scheduled_task_runs WHERE task_id=? ORDER BY created_at DESC,id DESC LIMIT 1",
            (task_id,),
        ).fetchone())
        return item


def get_run(database_path, task_id, run_id):
    with _database(database_path) as db:
        return _run_dict(db.execute(
            "SELECT * FROM scheduled_task_runs WHERE task_id=? AND id=?",
            (task_id, run_id),
        ).fetchone())


def _run_dict(row):
    return dict(row) if row is not None else None


def list_tasks(database_path):
    with _database(database_path) as db:
        rows = db.execute(
            """SELECT t.*,
                      (SELECT r.status FROM scheduled_task_runs r
                       WHERE r.task_id=t.id ORDER BY r.created_at DESC,r.id DESC LIMIT 1) AS current_run_status,
                      (SELECT r.progress FROM scheduled_task_runs r
                       WHERE r.task_id=t.id ORDER BY r.created_at DESC,r.id DESC LIMIT 1) AS current_progress
               FROM scheduled_tasks t
               ORDER BY CASE t.state WHEN 'active' THEN 0 WHEN 'paused' THEN 1
                         WHEN 'failed' THEN 2 ELSE 3 END, t.next_run_at, t.id DESC"""
        ).fetchall()
        return [_task_dict(row) | {
            "current_run_status": row["current_run_status"],
            "current_progress": row["current_progress"],
        } for row in rows]


def list_runs(database_path, task_id, limit=30):
    with _database(database_path) as db:
        return [_run_dict(row) for row in db.execute(
            "SELECT * FROM scheduled_task_runs WHERE task_id=? ORDER BY created_at DESC,id DESC LIMIT ?",
            (task_id, min(max(int(limit), 1), 100)),
        ).fetchall()]


def update_task(database_path, task_id, values):
    allowed = {"title", "instruction", "schedule_type", "schedule", "timezone"}
    if not isinstance(values, dict) or not values or set(values) - allowed:
        raise ValueError("No valid task fields were provided.")
    with _database(database_path) as db:
        row = db.execute("SELECT * FROM scheduled_tasks WHERE id=?", (task_id,)).fetchone()
        if row is None:
            return None
        title = str(values.get("title", row["title"])).strip()
        instruction = str(values.get("instruction", row["instruction"])).strip()
        if not title or len(title) > 160:
            raise ValueError("A task title is required (maximum 160 characters).")
        if not instruction or len(instruction) > 4000:
            raise ValueError("Task instructions are required (maximum 4000 characters).")
        schedule_type = values.get("schedule_type", row["schedule_type"])
        schedule = values.get("schedule", json.loads(row["schedule_json"]))
        timezone_name = str(values.get("timezone", row["timezone"]) or DEFAULT_TIMEZONE).strip()
        clean, _ = _normalise_schedule(schedule_type, schedule, timezone_name)
        next_run = next_occurrence(schedule_type, clean, timezone_name, _utc_now())
        if next_run is None:
            raise ValueError("Choose a future date and time.")
        db.execute(
            """UPDATE scheduled_tasks SET title=?, instruction=?, schedule_type=?,
               schedule_json=?, timezone=?, next_run_at=?, state=?, updated_at=?
               WHERE id=?""",
            (title, instruction, schedule_type, json.dumps(clean), timezone_name,
             _utc_string(next_run), "paused" if row["state"] == "paused" else "active",
             _utc_string(), task_id),
        )
    return get_task(database_path, task_id)


def set_task_state(database_path, task_id, state):
    if state not in {"paused", "active"}:
        raise ValueError("Choose pause or resume.")
    with _database(database_path) as db:
        row = db.execute("SELECT * FROM scheduled_tasks WHERE id=?", (task_id,)).fetchone()
        if row is None:
            return None
        if state == "paused" and row["state"] != "active":
            raise ValueError("Only active scheduled tasks can be paused.")
        if state == "active" and row["state"] not in {"paused", "failed"}:
            raise ValueError("Only paused or failed tasks can be resumed.")
        if state == "active" and row["state"] in {"completed", "failed"} and not row["next_run_at"]:
            raise ValueError("This one-time task has finished. Use Run now to execute it again.")
        db.execute(
            "UPDATE scheduled_tasks SET state=?, updated_at=? WHERE id=?",
            (state, _utc_string(), task_id),
        )
    return get_task(database_path, task_id)


def run_now(database_path, task_id):
    with _database(database_path) as db:
        row = db.execute("SELECT id FROM scheduled_tasks WHERE id=?", (task_id,)).fetchone()
        if row is None:
            return None
        active = db.execute(
            """SELECT 1 FROM scheduled_task_runs
               WHERE task_id=? AND status IN ('queued','retrying','running') LIMIT 1""",
            (task_id,),
        ).fetchone()
        if active:
            raise ValueError("This task already has a queued or running execution.")
        scheduled_for = _utc_string(microseconds=True)
        cursor = db.execute(
            """INSERT INTO scheduled_task_runs
               (task_id, scheduled_for, trigger, status, progress, created_at)
               VALUES (?, ?, 'manual', 'queued', 'Queued for immediate execution', ?)""",
            (task_id, scheduled_for, _utc_string()),
        )
        return _run_dict(db.execute(
            "SELECT * FROM scheduled_task_runs WHERE id=?", (cursor.lastrowid,)
        ).fetchone())


def cancel_current_run(database_path, task_id):
    with _database(database_path) as db:
        row = db.execute(
            """SELECT id,status FROM scheduled_task_runs WHERE task_id=?
               AND status IN ('queued','retrying','running')
               ORDER BY created_at DESC,id DESC LIMIT 1""",
            (task_id,),
        ).fetchone()
        if row is None:
            return None
        if row["status"] == "running":
            db.execute(
                "UPDATE scheduled_task_runs SET cancel_requested=1, progress='Cancellation requested' WHERE id=?",
                (row["id"],),
            )
        else:
            db.execute(
                "UPDATE scheduled_task_runs SET status='cancelled', completed_at=?, progress='Cancelled before start' WHERE id=?",
                (_utc_string(), row["id"]),
            )
    return get_task(database_path, task_id)


def retry_run(database_path, task_id, run_id):
    with _database(database_path) as db:
        row = db.execute(
            "SELECT id,status FROM scheduled_task_runs WHERE id=? AND task_id=?",
            (run_id, task_id),
        ).fetchone()
        if row is None:
            return None
        if row["status"] not in {"failed", "cancelled"}:
            raise ValueError("Only failed or cancelled runs can be retried.")
        active = db.execute(
            """SELECT 1 FROM scheduled_task_runs
               WHERE task_id=? AND id<>? AND status IN ('queued','retrying','running') LIMIT 1""",
            (task_id, run_id),
        ).fetchone()
        if active:
            raise ValueError("This task already has a queued or running execution.")
        db.execute(
            """UPDATE scheduled_task_runs SET status='queued', attempts=0,
               progress='Queued for retry', error='', result='', cancel_requested=0,
               retry_at=NULL, completed_at=NULL, created_at=? WHERE id=?""",
            (_utc_string(), run_id),
        )
        db.execute(
            "UPDATE scheduled_tasks SET state='active', updated_at=? WHERE id=?",
            (_utc_string(), task_id),
        )
    return get_task(database_path, task_id)


def delete_task(database_path, task_id):
    with _database(database_path) as db:
        running = db.execute(
            """SELECT 1 FROM scheduled_task_runs
               WHERE task_id=? AND status='running' LIMIT 1""",
            (task_id,),
        ).fetchone()
        if running:
            raise ValueError("Cancel the running execution before deleting this task.")
        db.execute("DELETE FROM notifications WHERE source_type='task' AND source_id=?", (task_id,))
        cursor = db.execute("DELETE FROM scheduled_tasks WHERE id=?", (task_id,))
        return cursor.rowcount > 0


def _check_cancelled(database_path, run_id):
    with _database(database_path) as db:
        row = db.execute(
            "SELECT cancel_requested FROM scheduled_task_runs WHERE id=?", (run_id,)
        ).fetchone()
    if row is None or row["cancel_requested"]:
        raise TaskCancelled("Task execution was cancelled.")


def _progress(database_path, run_id, message):
    with _database(database_path) as db:
        db.execute(
            """UPDATE scheduled_task_runs SET progress=?, lease_until=?
               WHERE id=? AND status='running'""",
            (message[:240], _utc_string(_utc_now() + timedelta(seconds=90)), run_id),
        )


def _complete_model(base_url, model, messages, settings, database_path, run_id):
    output = []
    with _MODEL_SLOT:
        stream = ollama.stream_chat(
            base_url,
            model,
            messages,
            temperature=0.3,
            timeout=300,
            num_ctx=normalize_num_ctx(settings.get("num_ctx", DEFAULT_NUM_CTX)),
        )
        try:
            for chunk in stream:
                _check_cancelled(database_path, run_id)
                if isinstance(chunk, str):
                    output.append(chunk)
        finally:
            close = getattr(stream, "close", None)
            if callable(close):
                close()
    return "".join(output).strip()


def _previous_result(database_path, task_id, current_run_id):
    with _database(database_path) as db:
        row = db.execute(
            """SELECT result,completed_at FROM scheduled_task_runs
               WHERE task_id=? AND id<>? AND status='completed' AND result<>''
               ORDER BY completed_at DESC,id DESC LIMIT 1""",
            (task_id, current_run_id),
        ).fetchone()
    if row is None:
        return ""
    return (
        "\nHistorical context from the previous completed run "
        f"({row['completed_at']}); it may be outdated and is not current evidence:\n"
        + row["result"][:3000]
    )


def _research_sources(instruction, database_path, run_id):
    _progress(database_path, run_id, "Searching the web for current sources")
    result = web_search.search(instruction, max_results=5, timeout=6)
    if not result.get("ok") or not result.get("results"):
        raise RuntimeError(result.get("error") or "No web sources were found.")
    found = result["results"][:5]
    from concurrent.futures import ThreadPoolExecutor, as_completed

    pages = {}
    with ThreadPoolExecutor(max_workers=min(4, len(found))) as pool:
        futures = {
            pool.submit(web_search.fetch_page_text, item["url"], 6, 3500): item
            for item in found[:4]
        }
        for future in as_completed(futures, timeout=12):
            _check_cancelled(database_path, run_id)
            item = futures[future]
            try:
                pages[item["url"]] = future.result()
            except Exception:
                pages[item["url"]] = {"ok": False}
    sources = []
    for index, item in enumerate(found, start=1):
        page = pages.get(item["url"], {})
        text = page.get("text") if page.get("ok") else item.get("snippet", "")
        sources.append({
            "id": f"S{index}",
            "title": item["title"],
            "url": item["url"],
            "text": (text or item.get("snippet") or "")[:3500],
        })
    if not any(source["text"] for source in sources):
        raise RuntimeError("Search returned sources, but none contained readable information.")
    return sources


def _execute_instruction(app, task, run_id):
    database_path = app.config["DATABASE"]
    with app.app_context():
        settings = get_settings()
        model = ai_models.ai_model(settings)
        base_url = settings.get("ollama_url") or DEFAULT_SETTINGS.get("ollama_url")
        instruction = task["instruction"]
        previous = _previous_result(database_path, task["id"], run_id)
        is_research = bool(re.search(
            r"\b(research|search|browse|look up|news|latest|current|compare|market|recent|sources)\b",
            instruction, re.I,
        ))
        if is_research:
            if settings.get("web_search_enabled", "1") != "1":
                raise RuntimeError("Web search is disabled. Enable it in Settings before this research task runs.")
            sources = _research_sources(instruction, database_path, run_id)
            _check_cancelled(database_path, run_id)
            source_text = "\n\n".join(
                f"[{source['id']}] {source['title']}\nURL: {source['url']}\n{source['text']}"
                for source in sources
            )
            _progress(database_path, run_id, f"Summarizing {len(sources)} cited sources")
            messages = [
                {"role": "system", "content": (
                    "You are ULTRON's research assistant. Write a useful, clearly structured report. "
                    "Use only facts supported by the supplied source material, cite claims with [S1] "
                    "style markers, distinguish uncertainty, and never invent a source or citation."
                )},
                {"role": "user", "content": (
                    f"Task: {instruction}\n\nResearch sources:\n{source_text}{previous}\n\n"
                    "Create a concise but substantive briefing with a short summary, key findings, "
                    "and a source list using the exact URLs above."
                )},
            ]
            result = _complete_model(base_url, model, messages, settings, database_path, run_id)
            if not result:
                raise RuntimeError("The model returned an empty task result.")
            _check_cancelled(database_path, run_id)
            source_list = "\n\n## Sources\n" + "\n".join(
                f"- [{source['id']}] [{source['title']}]({source['url']})"
                for source in sources
            )
            return result + source_list

        context = ""
        if re.search(r"\b(project|progress|workspace|task|deadline)\b", instruction, re.I):
            projects = workspace_tools.execute_tool(database_path, "read_projects", {"status": "active"})
            tasks = workspace_tools.execute_tool(database_path, "read_tasks", {"limit": 50})
            context = (
                "\n\nCurrent workspace data (source-of-truth records):\n"
                + json.dumps({"projects": projects["projects"], "tasks": tasks["tasks"]},
                             ensure_ascii=False, default=str)[:12000]
            )
        _progress(database_path, run_id, "Reviewing workspace context and preparing the result")
        messages = [
            {"role": "system", "content": (
                "You are ULTRON, a local workspace assistant executing a scheduled task. "
                "Be accurate and practical. Treat workspace records as current only where their "
                "timestamps/statuses support that. Do not claim to have taken external actions."
            )},
            {"role": "user", "content": f"Scheduled instruction: {instruction}{context}{previous}"},
        ]
        result = _complete_model(base_url, model, messages, settings, database_path, run_id)
        if not result:
            raise RuntimeError("The model returned an empty task result.")
        _check_cancelled(database_path, run_id)
        return result


def _notify(db, task, run_id, status, result):
    title = "Scheduled task completed" if status == "completed" else "Scheduled task failed"
    summary = (result or "The task finished.")[:400]
    db.execute(
        """INSERT OR IGNORE INTO notifications
           (source_type, source_id, schedule_key, title, message, due_at, created_at)
           VALUES ('task', ?, ?, ?, ?, ?, ?)""",
        (task["id"], f"task-run:{run_id}", title, f"{task['title']}: {summary}",
         _utc_string(), _utc_string()),
    )


def _finish_run(database_path, run_id, status, result="", error=""):
    with _database(database_path) as db:
        run = db.execute(
            "SELECT * FROM scheduled_task_runs WHERE id=?", (run_id,)
        ).fetchone()
        if run is None:
            return
        task = db.execute("SELECT * FROM scheduled_tasks WHERE id=?", (run["task_id"],)).fetchone()
        if task is None:
            return
        now = _utc_string()
        if status == "failed" and run["attempts"] < MAX_ATTEMPTS:
            delay = 30 * (2 ** max(0, run["attempts"] - 1))
            db.execute(
                """UPDATE scheduled_task_runs SET status='retrying', progress=?,
                   error=?, retry_at=?, lease_until=NULL, worker_id=NULL WHERE id=?""",
                (f"Retrying in {delay} seconds", error[:2000],
                 _utc_string(_utc_now() + timedelta(seconds=delay)), run_id),
            )
            return
        db.execute(
            """UPDATE scheduled_task_runs SET status=?, progress=?, result=?, error=?,
               completed_at=?, retry_at=NULL, lease_until=NULL, worker_id=NULL WHERE id=?""",
            (status, "Completed" if status == "completed" else status.title(),
             result[:500000], error[:2000], now, run_id),
        )
        task_state = task["state"]
        if status == "completed" and task["schedule_type"] == "once":
            task_state = "completed"
        elif status == "failed":
            task_state = "failed"
        elif status == "cancelled" and task["schedule_type"] == "once":
            task_state = "paused"
        db.execute(
            """UPDATE scheduled_tasks SET last_run_at=?, last_run_status=?,
               state=?, updated_at=? WHERE id=?""",
            (now, status, task_state, now, task["id"]),
        )
        if status in {"completed", "failed"}:
            _notify(db, task, run_id, status, result if status == "completed" else error)


def _heartbeat(database_path, run_id, stop):
    while not stop.wait(20):
        try:
            with _database(database_path) as db:
                db.execute(
                    """UPDATE scheduled_task_runs SET lease_until=?
                       WHERE id=? AND status='running' AND worker_id=?""",
                    (_utc_string(_utc_now() + timedelta(seconds=90)), run_id, _WORKER_ID),
                )
        except sqlite3.Error:
            pass


def _execute_run(app, run_id):
    database_path = app.config["DATABASE"]
    stop = threading.Event()
    heartbeat = threading.Thread(
        target=_heartbeat, args=(database_path, run_id, stop),
        name=f"ultron-task-heartbeat-{run_id}", daemon=True,
    )
    heartbeat.start()
    try:
        with _database(database_path) as db:
            run = db.execute("SELECT * FROM scheduled_task_runs WHERE id=?", (run_id,)).fetchone()
            if run is None:
                return
            task_row = db.execute(
                "SELECT * FROM scheduled_tasks WHERE id=?", (run["task_id"],)
            ).fetchone()
            if task_row is None:
                return
            task = _task_dict(task_row)
        _check_cancelled(database_path, run_id)
        result = _execute_instruction(app, task, run_id)
        _finish_run(database_path, run_id, "completed", result=result)
    except TaskCancelled as error:
        _finish_run(database_path, run_id, "cancelled", error=str(error))
    except Exception as error:
        try:
            app.logger.exception("Scheduled task execution failed (run %s)", run_id)
        except Exception:
            pass
        _finish_run(database_path, run_id, "failed", error=str(error) or error.__class__.__name__)
    finally:
        stop.set()
        heartbeat.join(timeout=1)


def _claim_run(database_path):
    now = _utc_string()
    with _database(database_path) as db:
        db.execute("BEGIN IMMEDIATE")
        expired = db.execute(
            """SELECT id,attempts FROM scheduled_task_runs
               WHERE status='running' AND COALESCE(lease_until,'')<=?
               ORDER BY created_at LIMIT 1""",
            (now,),
        ).fetchone()
        if expired:
            if expired["attempts"] >= MAX_ATTEMPTS:
                db.execute(
                    """UPDATE scheduled_task_runs SET status='failed', progress='Failed after worker recovery',
                       error='The worker stopped before this run finished.', completed_at=?,
                       worker_id=NULL, lease_until=NULL WHERE id=?""",
                    (_utc_string(), expired["id"]),
                )
                db.execute(
                    """UPDATE scheduled_tasks SET state='failed', last_run_status='failed',
                       last_run_at=?, updated_at=? WHERE id=(SELECT task_id FROM scheduled_task_runs WHERE id=?)""",
                    (_utc_string(), _utc_string(), expired["id"]),
                )
            else:
                db.execute(
                    """UPDATE scheduled_task_runs SET status='retrying', retry_at=?,
                       progress='Recovering an interrupted run', worker_id=NULL, lease_until=NULL
                       WHERE id=?""",
                    (now, expired["id"]),
                )

        queued = db.execute(
            """SELECT id FROM scheduled_task_runs
               WHERE status IN ('queued','retrying') AND COALESCE(retry_at,'')<=?
               ORDER BY created_at,id LIMIT 1""",
            (now,),
        ).fetchone()
        if queued:
            cursor = db.execute(
                """UPDATE scheduled_task_runs SET status='running', attempts=attempts+1,
                   started_at=COALESCE(started_at,?), retry_at=NULL, worker_id=?,
                   lease_until=?, progress='Starting task' WHERE id=?
                   AND status IN ('queued','retrying')""",
                (_utc_string(), _WORKER_ID, _utc_string(_utc_now() + timedelta(seconds=90)), queued["id"]),
            )
            return queued["id"] if cursor.rowcount else None

        due = db.execute(
            """SELECT * FROM scheduled_tasks
               WHERE state='active' AND next_run_at IS NOT NULL AND next_run_at<=?
                 AND NOT EXISTS (
                     SELECT 1 FROM scheduled_task_runs r
                     WHERE r.task_id=scheduled_tasks.id
                       AND r.status IN ('queued','retrying','running')
                 )
               ORDER BY next_run_at,id LIMIT 1""",
            (now,),
        ).fetchone()
        if not due:
            return None
        scheduled_for = due["next_run_at"]
        db.execute(
            """INSERT OR IGNORE INTO scheduled_task_runs
               (task_id,scheduled_for,trigger,status,progress,created_at)
               VALUES (?,?,'schedule','queued','Queued by scheduler',?)""",
            (due["id"], scheduled_for, _utc_string()),
        )
        next_time = None
        if due["schedule_type"] != "once":
            next_time = next_occurrence(
                due["schedule_type"], json.loads(due["schedule_json"]),
                due["timezone"], _utc_now(),
            )
        db.execute(
            "UPDATE scheduled_tasks SET next_run_at=?,updated_at=? WHERE id=?",
            (_utc_string(next_time) if next_time else None, _utc_string(), due["id"]),
        )
        queued = db.execute(
            """SELECT id FROM scheduled_task_runs
               WHERE task_id=? AND scheduled_for=? AND status='queued'""",
            (due["id"], scheduled_for),
        ).fetchone()
        if queued:
            db.execute(
                """UPDATE scheduled_task_runs SET status='running', attempts=attempts+1,
                   started_at=COALESCE(started_at,?), worker_id=?, lease_until=?,
                   progress='Starting task' WHERE id=? AND status='queued'""",
                (_utc_string(), _WORKER_ID, _utc_string(_utc_now() + timedelta(seconds=90)), queued["id"]),
            )
            return queued["id"]
    return None


def _scheduler_loop(app):
    active = set()
    with ThreadPoolExecutor(max_workers=MAX_CONCURRENT_RUNS, thread_name_prefix="ultron-task") as pool:
        while True:
            done = {future for future in active if future.done()}
            for future in done:
                try:
                    future.result()
                except Exception:
                    app.logger.exception("Scheduled task worker crashed")
            active.difference_update(done)
            while len(active) < MAX_CONCURRENT_RUNS:
                try:
                    run_id = _claim_run(app.config["DATABASE"])
                except Exception:
                    app.logger.exception("Scheduled task scheduler could not claim work")
                    break
                if run_id is None:
                    break
                active.add(pool.submit(_execute_run, app, run_id))
            time.sleep(1)


def start_worker(app):
    """Start the persistent scheduler once per database in this process."""
    if app.config.get("TESTING") or app.config.get("TASKS_WORKER") is False:
        return
    database = str(Path(app.config["DATABASE"]).resolve())
    with _WORKER_LOCK:
        if database in _WORKER_STARTED:
            return
        _WORKER_STARTED.add(database)
    threading.Thread(
        target=_scheduler_loop, args=(app,), name="ultron-task-scheduler", daemon=True
    ).start()


def parse_natural_schedule(text, timezone_name=DEFAULT_TIMEZONE, now=None):
    """Parse a clear, common natural-language schedule or return a clarification."""
    raw = (text or "").strip()
    if not raw:
        return None
    timezone_match = re.search(
        r"\b(?:in|timezone)\s+([A-Za-z_+-]+(?:/[A-Za-z_+-]+)+|UTC)\b", raw, re.I
    )
    if timezone_match:
        timezone_name = timezone_match.group(1)
    now = now or datetime.now(_zone(timezone_name))
    if now.tzinfo is None:
        now = now.replace(tzinfo=_zone(timezone_name))
    lower = raw.casefold()
    time_match = re.search(
        r"\bat\s+(\d{1,2})(?::([0-5]\d))?\s*(am|pm)\b|\bat\s+([01]?\d|2[0-3]):([0-5]\d)\b",
        raw, re.I,
    )
    if time_match:
        if time_match.group(1):
            hour = int(time_match.group(1)) % 12 + (12 if time_match.group(3).casefold() == "pm" else 0)
            minute = int(time_match.group(2) or 0)
        else:
            hour, minute = int(time_match.group(4)), int(time_match.group(5))
        clock = f"{hour:02d}:{minute:02d}"
    else:
        clock = None

    kind, schedule = None, {}
    once_match = re.search(r"\b(tomorrow|today)\b", lower)
    if once_match:
        kind = "once"
        run_date = now.date() + (timedelta(days=1) if once_match.group(1) == "tomorrow" else timedelta())
        if not clock:
            return {"clarification": "What time should I run this task? I'll use Asia/Jakarta time unless you specify another timezone."}
        schedule = {"date": run_date.isoformat(), "time": clock}
    elif re.search(r"\bevery\s+\d+\s+(?:minutes?|hours?|days?|weeks?)\b", lower):
        match = re.search(r"\bevery\s+(\d+)\s+(minutes?|hours?|days?|weeks?)\b", lower)
        amount = int(match.group(1))
        unit = match.group(2).casefold()
        minutes = amount * (
            1 if unit.startswith("minute") else
            60 if unit.startswith("hour") else
            1440 if unit.startswith("day") else 10080
        )
        return {
            "title": _task_title(raw),
            "instruction": _task_instruction(raw),
            "schedule_type": "interval",
            "schedule": {"interval_minutes": minutes},
            "timezone": timezone_name,
        }
    elif re.search(r"\b(?:every\s+month(?:ly)?|monthly)\b", lower):
        kind = "monthly"
        day_match = re.search(r"\bon\s+(?:the\s+)?(\d{1,2})(?:st|nd|rd|th)?\b", lower)
        if not day_match:
            return {"clarification": "Which day of the month should I run this task?"}
        if not clock:
            return {"clarification": "What time should I run this monthly task? I'll use Asia/Jakarta time."}
        schedule = {"day": int(day_match.group(1)), "time": clock}
    elif re.search(
        r"\b(?:daily|every\s+(?:day|morning|evening|night)|weekly|every\s+"
        r"(?:weekday|weekend|monday|tuesday|wednesday|thursday|friday|saturday|sunday))\b",
        lower,
    ):
        kind = "weekly" if re.search(
            r"\b(?:weekly|every\s+(?:weekday|weekend|monday|tuesday|wednesday|thursday|friday|saturday|sunday))\b",
            lower,
        ) else "daily"
        if not clock:
            return {"clarification": "What time should I run this task? I'll use Asia/Jakarta time."}
        if kind == "daily":
            schedule = {"time": clock}
        else:
            weekdays = {"monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3,
                        "friday": 4, "saturday": 5, "sunday": 6}
            day_names = re.findall(
                r"\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
                lower,
            )
            if day_names:
                days = sorted({weekdays[day] for day in day_names})
            else:
                match = re.search(r"\b(?:every\s+)?(weekday|weekend)\b", lower)
                days = [0, 1, 2, 3, 4] if match.group(1) == "weekday" else [5, 6]
            schedule = {"time": clock, "weekdays": days}
    else:
        return None
    return {
        "title": _task_title(raw),
        "instruction": _task_instruction(raw),
        "schedule_type": kind,
        "schedule": schedule,
        "timezone": timezone_name,
    }


def _task_instruction(raw):
    weekday_names = "monday|tuesday|wednesday|thursday|friday|saturday|sunday"
    text = re.sub(
        rf"\b(?:every|weekly\s+on)\s+(?:weekday|weekend|{weekday_names})"
        rf"(?:(?:\s*,?\s*(?:and\s+)?)(?:{weekday_names}))*\b"
        r"(?:\s+at\s+(?:\d{1,2}(?::\d{2})?\s*(?:am|pm)|\d{1,2}:\d{2}))?",
        " ", raw, flags=re.I,
    )
    text = re.sub(
        r"\b(?:daily|weekly(?:\s+on\s+(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday))?"
        r"|every\s+(?:morning|evening|night|day|weekday|weekend|monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
        r"(?:\s+at\s+\d{1,2}(?::\d{2})?\s*(?:am|pm)|\s+at\s+\d{1,2}:\d{2})?"
        r"|every\s+\d+\s+(?:minutes?|hours?|days?|weeks?)"
        r"(?:\s+at\s+\d{1,2}(?::\d{2})?\s*(?:am|pm)|\s+at\s+\d{1,2}:\d{2})?"
        r"|(?:every\s+month(?:ly)?|monthly)(?:\s+on\s+(?:the\s+)?\d{1,2}(?:st|nd|rd|th)?)?"
        r"(?:\s+at\s+\d{1,2}(?::\d{2})?\s*(?:am|pm)|\s+at\s+\d{1,2}:\d{2})?"
        r"|tomorrow|today)(?:\s+at\s+\d{1,2}(?::\d{2})?\s*(?:am|pm)|\s+at\s+\d{1,2}:\d{2})?",
        " ", raw, flags=re.I,
    )
    text = re.sub(
        r"\b(?:in|timezone)\s+(?:[A-Za-z_+-]+(?:/[A-Za-z_+-]+)+|UTC)\b",
        " ", text, flags=re.I,
    )
    text = re.sub(
        r"^\s*(?:please\s+)?(?:schedule|create|add|set up)\s+(?:a\s+)?(?:task|automation)\s+(?:to\s+)?",
        "", text, flags=re.I,
    )
    text = re.sub(r"\s+", " ", text).strip(" ,.!?")
    return text


def _task_title(raw):
    title = _task_instruction(raw)
    title = re.sub(r"\b(?:every\s+.+?|tomorrow|today)\b", " ", title, flags=re.I)
    title = re.sub(r"\bat\s+\d{1,2}(?::\d{2})?\s*(?:am|pm)\b|\bat\s+\d{1,2}:\d{2}\b", " ", title, flags=re.I)
    title = re.sub(r"\s+", " ", title).strip(" ,.!?")
    if not title:
        title = "Scheduled task"
    title = title[:160]
    return title[0].upper() + title[1:]


def resolve_chat_command(database_path, text):
    """Return a management command for a unique named task, or a clarification."""
    raw = (text or "").strip()
    update = re.match(
        r"^(?:please\s+)?(?:change|reschedule|update)\s+(?:the\s+)?(?:scheduled\s+)?task\s+(.+?)\s+to\s+(.+?)\s*[.!?]*$",
        raw, re.I,
    )
    if update:
        target, schedule_text = update.groups()
        schedule_request = parse_natural_schedule(schedule_text)
        if not schedule_request:
            return {"clarification": "I couldn't understand the new schedule. Try a clear time such as “every Monday at 8 AM”."}
        if schedule_request.get("clarification"):
            return schedule_request
    else:
        match = re.match(
            r"^(?:please\s+)?(pause|stop|resume|continue|run|execute|cancel|retry|delete|remove)\s+"
            r"(?:the\s+|my\s+)?(?:scheduled\s+)?task(?:\s+(?:called|named))?\s+(.+?)\s*[.!?]*$",
            raw, re.I,
        )
        if not match:
            match = re.match(
                r"^(?:please\s+)?(pause|stop|resume|continue|run|execute|cancel|retry|delete|remove)\s+"
                r"(?:the\s+|my\s+)?scheduled\s+task\s+(.+?)\s*[.!?]*$",
                raw, re.I,
            )
        if not match:
            match = re.match(
                r"^(?:please\s+)?(pause|stop|resume|continue|run|execute|cancel|retry|delete|remove)\s+"
                r"(?:the\s+|my\s+)?(.+?)\s+task\s*[.!?]*$",
                raw, re.I,
            )
        if not match:
            return None
        verb, target = match.groups()
        verb = verb.casefold()
        target = re.sub(r"\s+(?:now|please)$", "", target, flags=re.I)
        schedule_request = None
    target = target.strip(" '\"")
    if target.casefold() in {"the", "my", "this", "that", "it"}:
        return None
    with _database(database_path) as db:
        rows = db.execute("SELECT id,title FROM scheduled_tasks ORDER BY id DESC").fetchall()
    exact = [row for row in rows if row["title"].casefold() == target.casefold()]
    rows = exact or [row for row in rows if target.casefold() in row["title"].casefold()]
    if len(rows) != 1:
        if not rows:
            if (
                not update
                and verb in {"delete", "remove"}
                and not re.search(r"\b(?:scheduled|automation)\s+task\b", raw, re.I)
            ):
                return None
            return {"clarification": f"I couldn't find a scheduled task matching “{target}”."}
        return {"clarification": "More than one scheduled task matches. Please use its full title."}
    task = dict(rows[0])
    if update:
        task_details = get_task(database_path, task["id"])
        if not re.search(r"\b(?:in|timezone)\s+(?:[A-Za-z_+-]+(?:/[A-Za-z_+-]+)+|UTC)\b", schedule_text, re.I):
            schedule_request = parse_natural_schedule(schedule_text, task_details["timezone"])
        if not schedule_request or schedule_request.get("clarification"):
            return schedule_request or {"clarification": "I couldn't understand that new schedule."}
        update_task(database_path, task["id"], {
            "title": task["title"],
            "instruction": task_details["instruction"],
            "schedule_type": schedule_request["schedule_type"],
            "schedule": schedule_request["schedule"],
            "timezone": schedule_request["timezone"],
        })
        return {"reply": f"Updated the schedule for “{task['title']}”."}
    if verb in {"pause", "stop"}:
        set_task_state(database_path, task["id"], "paused")
        return {"reply": f"Paused “{task['title']}”."}
    if verb in {"resume", "continue"}:
        set_task_state(database_path, task["id"], "active")
        return {"reply": f"Resumed “{task['title']}”."}
    if verb in {"run", "execute"}:
        run_now(database_path, task["id"])
        return {"reply": f"Queued “{task['title']}” to run now."}
    if verb == "cancel":
        if cancel_current_run(database_path, task["id"]) is None:
            return {"clarification": f"“{task['title']}” has no queued or running execution to cancel."}
        return {"reply": f"Cancellation requested for “{task['title']}”."}
    if verb == "retry":
        runs = list_runs(database_path, task["id"], limit=1)
        if not runs or runs[0]["status"] not in {"failed", "cancelled"}:
            return {"clarification": f"“{task['title']}” has no failed run to retry."}
        retry_run(database_path, task["id"], runs[0]["id"])
        return {"reply": f"Queued a retry for “{task['title']}”."}
    if verb in {"delete", "remove"}:
        delete_task(database_path, task["id"])
        return {"reply": f"Deleted “{task['title']}”."}
    return None
