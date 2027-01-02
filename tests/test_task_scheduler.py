import os
import json
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from datetime import datetime, timedelta
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from zoneinfo import ZoneInfo

from ultron import create_app
from ultron.blueprints import chat as chat_blueprint
from ultron.services import task_scheduler


class ScheduledTaskTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.database = os.path.join(self.temporary.name, "tasks.db")
        self.app = create_app({
            "TESTING": True,
            "DATABASE": self.database,
            "TASKS_WORKER": False,
        })
        self.client = self.app.test_client()

    def tearDown(self):
        self.temporary.cleanup()

    def create_interval_task(self, title="AI briefing", instruction="Research AI news"):
        return task_scheduler.create_task(
            self.database, title, instruction, "interval", {"interval_minutes": 60}
        )

    def test_timezone_aware_recurrence_and_dst(self):
        after = datetime.fromisoformat("2025-03-08T14:00:00+00:00")
        next_time = task_scheduler.next_occurrence(
            "weekly", {"time": "09:00", "weekdays": [6]}, "America/New_York", after
        )
        self.assertEqual(next_time.isoformat(), "2025-03-09T13:00:00+00:00")

        jakarta = task_scheduler.next_occurrence(
            "weekly", {"time": "07:00", "weekdays": [4]}, "Asia/Jakarta",
            datetime.fromisoformat("2025-01-03T08:30:00+00:00"),
        )
        self.assertEqual(jakarta.isoformat(), "2025-01-10T00:00:00+00:00")

    def test_natural_language_schedules_and_missing_time_clarification(self):
        daily = task_scheduler.parse_natural_schedule(
            "Every morning at 7 AM, research AI news and prepare a briefing.",
            now=datetime(2025, 1, 1, 12, tzinfo=ZoneInfo("Asia/Jakarta")),
        )
        self.assertEqual(daily["schedule_type"], "daily")
        self.assertEqual(daily["schedule"], {"time": "07:00"})
        self.assertEqual(daily["instruction"], "research AI news and prepare a briefing")

        once = task_scheduler.parse_natural_schedule(
            "Tomorrow at 9 AM, research this topic and save a report.",
            now=datetime(2025, 1, 1, 12, tzinfo=ZoneInfo("Asia/Jakarta")),
        )
        self.assertEqual(once["schedule_type"], "once")
        self.assertEqual(once["schedule"]["date"], "2025-01-02")
        self.assertEqual(once["schedule"]["time"], "09:00")

        weekly = task_scheduler.parse_natural_schedule(
            "Weekly on Monday and Friday at 8 AM in America/Los_Angeles, review project progress.",
            now=datetime(2025, 1, 1, 12, tzinfo=ZoneInfo("America/Los_Angeles")),
        )
        self.assertEqual(weekly["schedule_type"], "weekly")
        self.assertEqual(weekly["schedule"], {"time": "08:00", "weekdays": [0, 4]})
        self.assertEqual(weekly["timezone"], "America/Los_Angeles")

        monthly = task_scheduler.parse_natural_schedule(
            "Monthly on the 31st at 8 AM, prepare a project report.",
            now=datetime(2025, 1, 1, 12, tzinfo=ZoneInfo("Asia/Jakarta")),
        )
        self.assertEqual(monthly["schedule_type"], "monthly")
        self.assertEqual(monthly["schedule"]["day"], 31)

        unclear = task_scheduler.parse_natural_schedule(
            "Every Friday, review my project progress.",
            now=datetime(2025, 1, 1, 12, tzinfo=ZoneInfo("Asia/Jakarta")),
        )
        self.assertIn("clarification", unclear)

    def test_api_creation_validation_pause_resume_and_dashboard(self):
        run_date = (
            datetime.now(ZoneInfo("Asia/Jakarta")).date() + timedelta(days=2)
        ).isoformat()
        response = self.client.post("/api/scheduled-tasks", json={
            "title": "Project check-in",
            "instruction": "Review current project progress and save a summary.",
            "schedule_type": "once",
            "schedule": {"date": run_date, "time": "09:00"},
            "timezone": "Asia/Jakarta",
        })
        self.assertEqual(response.status_code, 201)
        task = response.get_json()["task"]
        self.assertEqual(task["timezone"], "Asia/Jakarta")
        self.assertIsNotNone(task["next_run_at"])

        self.assertEqual(
            self.client.post(f"/api/scheduled-tasks/{task['id']}/pause").status_code, 200
        )
        self.assertEqual(
            self.client.post(f"/api/scheduled-tasks/{task['id']}/resume").status_code, 200
        )
        dashboard = self.client.get("/tasks").get_data(as_text=True)
        self.assertIn("Scheduled tasks", dashboard)
        self.assertIn("scheduled-tasks-initial", dashboard)
        self.assertIn("Project check-in", dashboard)
        self.assertIn(
            f'value="{datetime.now(ZoneInfo("Asia/Jakarta")).date().isoformat()}"',
            dashboard,
        )
        self.assertIn('name="time" value="07:00"', dashboard)
        self.assertIn('id="task-date-picker" role="dialog"', dashboard)
        self.assertIn('id="task-time-picker" role="dialog"', dashboard)
        self.assertIn('class="panel task-card" data-task-id=', dashboard)
        self.assertNotIn("Loading scheduled tasks", dashboard)
        self.assertNotIn("Manual tasks", dashboard)
        self.assertNotIn("Schedule from chat", dashboard)
        self.assertEqual(
            self.client.post("/api/scheduled-tasks", json={
                "title": "Bad interval", "instruction": "Check something",
                "schedule_type": "interval", "schedule": {"interval_minutes": 1},
            }).status_code,
            400,
        )

    def test_missed_execution_is_claimed_once_and_restart_lease_recovers(self):
        task = self.create_interval_task()
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute(
                "UPDATE scheduled_tasks SET next_run_at=? WHERE id=?",
                ("2000-01-01T00:00:00+00:00", task["id"]),
            )
        run_id = task_scheduler._claim_run(self.database)
        self.assertIsNotNone(run_id)
        self.assertIsNone(task_scheduler._claim_run(self.database))
        with closing(sqlite3.connect(self.database)) as db, db:
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) FROM scheduled_task_runs WHERE task_id=?", (task["id"],)
                ).fetchone()[0],
                1,
            )
            db.execute(
                """UPDATE scheduled_task_runs SET status='running', attempts=1,
                   worker_id='dead-worker', lease_until='2000-01-01T00:00:00+00:00'
                   WHERE id=?""",
                (run_id,),
            )
        recovered_id = task_scheduler._claim_run(self.database)
        self.assertEqual(recovered_id, run_id)
        with closing(sqlite3.connect(self.database)) as db, db:
            status, attempts = db.execute(
                "SELECT status,attempts FROM scheduled_task_runs WHERE id=?", (run_id,)
            ).fetchone()
        self.assertEqual((status, attempts), ("running", 2))

    def test_concurrent_scheduler_claims_do_not_duplicate_an_occurrence(self):
        task = self.create_interval_task()
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute(
                "UPDATE scheduled_tasks SET next_run_at=? WHERE id=?",
                ("2000-01-01T00:00:00+00:00", task["id"]),
            )
        barrier = threading.Barrier(2)

        def claim():
            barrier.wait()
            return task_scheduler._claim_run(self.database)

        with ThreadPoolExecutor(max_workers=2) as pool:
            claimed = list(pool.map(lambda _index: claim(), range(2)))
        self.assertEqual(sum(run_id is not None for run_id in claimed), 1)
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) FROM scheduled_task_runs WHERE task_id=?", (task["id"],)
                ).fetchone()[0],
                1,
            )

    def test_run_now_prevents_same_task_overlap_and_can_be_cancelled(self):
        task = self.create_interval_task()
        queued = task_scheduler.run_now(self.database, task["id"])
        with self.assertRaisesRegex(ValueError, "already has"):
            task_scheduler.run_now(self.database, task["id"])
        task_scheduler.cancel_current_run(self.database, task["id"])
        with closing(sqlite3.connect(self.database)) as db, db:
            status = db.execute(
                "SELECT status FROM scheduled_task_runs WHERE id=?", (queued["id"],)
            ).fetchone()[0]
        self.assertEqual(status, "cancelled")

    def test_retry_exhaustion_records_failure_notification(self):
        task = self.create_interval_task()
        run = task_scheduler.run_now(self.database, task["id"])
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute(
                "UPDATE scheduled_task_runs SET status='running',attempts=3 WHERE id=?",
                (run["id"],),
            )
        task_scheduler._finish_run(self.database, run["id"], "failed", error="model unavailable")
        with closing(sqlite3.connect(self.database)) as db, db:
            status = db.execute(
                "SELECT status FROM scheduled_task_runs WHERE id=?", (run["id"],)
            ).fetchone()[0]
            state = db.execute(
                "SELECT state FROM scheduled_tasks WHERE id=?", (task["id"],)
            ).fetchone()[0]
            notification = db.execute(
                "SELECT source_type,title FROM notifications WHERE source_id=?", (task["id"],)
            ).fetchone()
        self.assertEqual(status, "failed")
        self.assertEqual(state, "failed")
        self.assertEqual(tuple(notification), ("task", "Scheduled task failed"))

    def test_transient_failure_retries_and_background_completion_delivers_result(self):
        task = self.create_interval_task()
        run = task_scheduler.run_now(self.database, task["id"])
        self.assertEqual(task_scheduler._claim_run(self.database), run["id"])
        task_scheduler._finish_run(self.database, run["id"], "failed", error="temporary")
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute(
                "UPDATE scheduled_task_runs SET retry_at='2000-01-01T00:00:00+00:00' WHERE id=?",
                (run["id"],),
            )
        self.assertEqual(task_scheduler._claim_run(self.database), run["id"])
        with patch.object(task_scheduler, "_execute_instruction", return_value="Useful result"):
            task_scheduler._execute_run(self.app, run["id"])
        with closing(sqlite3.connect(self.database)) as db:
            status, attempts, result = db.execute(
                "SELECT status,attempts,result FROM scheduled_task_runs WHERE id=?", (run["id"],)
            ).fetchone()
            notice = db.execute(
                "SELECT title FROM notifications WHERE source_id=? AND source_type='task'",
                (task["id"],),
            ).fetchone()
        self.assertEqual((status, attempts), ("completed", 2))
        self.assertIn("Useful result", result)
        self.assertEqual(notice[0], "Scheduled task completed")
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute(
                "UPDATE notifications SET created_at='2000-01-01T00:00:00+00:00' WHERE source_id=?",
                (task["id"],),
            )
        notification_payload = self.client.get("/api/notifications").get_json()
        notice = next(item for item in notification_payload["notifications"] if item["source_type"] == "task")
        self.assertIn(notice["id"], [item["id"] for item in notification_payload["new"]])
        self.assertEqual(notice["task_title"], task["title"])
        self.assertEqual(notice["summary"], "Useful result")
        self.assertEqual(notice["href"], f"/?notification={notice['id']}")
        self.assertEqual(self.client.get(notice["href"]).status_code, 200)
        target_payload = self.client.get(
            f"/api/notifications?notification={notice['id']}"
        ).get_json()
        self.assertEqual(target_payload["notifications"][0]["id"], notice["id"])
        detail = self.client.get(
            f"/api/scheduled-tasks/{task['id']}?run={run['id']}"
        ).get_json()["task"]
        self.assertIn("Useful result", detail["runs"][0]["result"])
        self.assertNotIn("Saved to Documents as document #", detail["runs"][0]["result"])
        with closing(sqlite3.connect(self.database)) as db, db:
            for index in range(45):
                db.execute(
                    """INSERT INTO notifications
                       (source_type,source_id,schedule_key,title,message,due_at,created_at)
                       VALUES ('event',?,?, 'Reminder', 'Older reminder', ?, ?)""",
                    (
                        index + 1,
                        f"older-reminder-{index}",
                        "2027-01-03T00:00:00+00:00",
                        f"2027-01-03T00:{index:02}:00+00:00",
                    ),
                )
        target_payload = self.client.get(
            f"/api/notifications?notification={notice['id']}"
        ).get_json()
        self.assertEqual(target_payload["notifications"][0]["id"], notice["id"])

    def test_running_execution_cancellation_is_observed(self):
        task = self.create_interval_task()
        run = task_scheduler.run_now(self.database, task["id"])
        self.assertEqual(task_scheduler._claim_run(self.database), run["id"])
        task_scheduler.cancel_current_run(self.database, task["id"])
        with patch.object(task_scheduler, "_execute_instruction") as execute:
            task_scheduler._execute_run(self.app, run["id"])
        execute.assert_not_called()
        with closing(sqlite3.connect(self.database)) as db:
            status = db.execute(
                "SELECT status FROM scheduled_task_runs WHERE id=?", (run["id"],)
            ).fetchone()[0]
        self.assertEqual(status, "cancelled")

    def test_research_task_result_stays_in_history_and_notification_with_sources(self):
        task = self.create_interval_task(instruction="Research AI news and prepare a briefing")
        run = task_scheduler.run_now(self.database, task["id"])
        claimed = task_scheduler._claim_run(self.database)
        self.assertEqual(claimed, run["id"])
        fake_results = {
            "ok": True,
            "results": [
                {"title": "Source one", "url": "https://example.com/1", "snippet": "Snippet one"},
                {"title": "Source two", "url": "https://example.com/2", "snippet": "Snippet two"},
            ],
        }
        with (
            patch.object(task_scheduler.web_search, "search", return_value=fake_results),
            patch.object(task_scheduler.web_search, "fetch_page_text", side_effect=[
                {"ok": True, "text": "Verified source text [S1]."},
                {"ok": True, "text": "Second verified source text [S2]."},
            ]),
            patch.object(task_scheduler.ollama, "stream_chat", return_value=iter(["Findings [S1]."])),
        ):
            result = task_scheduler._execute_instruction(
                self.app, task_scheduler.get_task(self.database, task["id"]), run["id"]
            )
        self.assertIn("Findings [S1].", result)
        self.assertIn("## Sources", result)
        self.assertIn("https://example.com/1", result)
        self.assertNotIn("Saved to Documents as document #", result)
        reports = self.client.get("/api/research-reports").get_json()["reports"]
        self.assertEqual(reports, [])
        with closing(sqlite3.connect(self.database)) as db:
            document_count = db.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        self.assertEqual(document_count, 0)
        task_scheduler._finish_run(
            self.database, run["id"], "completed", result=result
        )
        notice = next(
            item for item in self.client.get("/api/notifications").get_json()["notifications"]
            if item["source_type"] == "task"
        )
        self.assertEqual(notice["href"], f"/?notification={notice['id']}")
        self.assertEqual(notice["summary"], result)
        targeted = self.client.get(
            f"/api/notifications?notification={notice['id']}"
        ).get_json()["notifications"][0]
        self.assertEqual(targeted["summary"], result)

    def test_legacy_research_notification_opens_its_summary(self):
        task = self.create_interval_task()
        report = task_scheduler.workspace_tools.execute_tool(
            self.database, "create_report", {
                "title": "AI briefing",
                "prompt": "Research AI news",
                "content": "Cited findings from the old task.",
            },
        )["report"]
        run = task_scheduler.run_now(self.database, task["id"])
        task_scheduler._claim_run(self.database)
        task_scheduler._finish_run(
            self.database, run["id"], "completed",
            result=f"Summary text.\n\nSaved to Research as report #{report['id']}.",
        )
        notice = next(
            item for item in self.client.get("/api/notifications").get_json()["notifications"]
            if item["source_type"] == "task"
        )
        self.assertEqual(notice["href"], f"/?notification={notice['id']}")
        self.assertEqual(notice["summary"], "Summary text.")
        with closing(sqlite3.connect(self.database)) as db:
            document_count = db.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        self.assertEqual(document_count, 0)

    def test_chat_has_explicit_scheduled_task_tools_and_no_legacy_task_tool(self):
        registry_names = chat_blueprint._web_tool_registry(
            {"web_search_enabled": "0"}
        ).names()
        self.assertIn("create_scheduled_task", registry_names)
        self.assertIn("read_scheduled_tasks", registry_names)
        self.assertIn("pause_scheduled_task", registry_names)
        self.assertIn("retry_scheduled_task_run", registry_names)
        self.assertNotIn("create_task", registry_names)
        self.assertFalse(chat_blueprint._scheduled_task_action_matches(
            "create_scheduled_task", "Every Friday, review project progress."
        ))
        self.assertTrue(chat_blueprint._scheduled_task_action_matches(
            "create_scheduled_task", "Every Friday at 9 AM, review project progress."
        ))
        self.assertFalse(chat_blueprint._scheduled_task_action_matches(
            "create_scheduled_task", "What does a scheduled task do?"
        ))

        created = chat_blueprint._execute_scheduled_task_tool(self.database, "create_scheduled_task", {
            "title": "Project review",
            "instruction": "Review project progress",
            "schedule_type": "interval",
            "schedule": {"interval_minutes": 60},
        })["task"]
        self.assertEqual(created["timezone"], "Asia/Jakarta")
        self.assertEqual(chat_blueprint._execute_scheduled_task_tool(
            self.database, "pause_scheduled_task", {"target": "Project review"}
        )["task"]["state"], "paused")
        updated = chat_blueprint._execute_scheduled_task_tool(
            self.database, "update_scheduled_task",
            {"target": "Project review", "title": "Weekly project review"},
        )["task"]
        self.assertEqual(updated["title"], "Weekly project review")
        self.assertEqual(chat_blueprint._execute_scheduled_task_tool(
            self.database, "resume_scheduled_task", {"id": created["id"]}
        )["task"]["state"], "active")

        queued = chat_blueprint._execute_scheduled_task_tool(
            self.database, "run_scheduled_task_now", {"id": created["id"]}
        )["run"]
        self.assertEqual(queued["status"], "queued")
        self.assertEqual(chat_blueprint._execute_scheduled_task_tool(
            self.database, "cancel_scheduled_task_run", {"id": created["id"]}
        )["task"]["latest_run"]["status"], "cancelled")
        retried = chat_blueprint._execute_scheduled_task_tool(
            self.database, "retry_scheduled_task_run",
            {"id": created["id"], "run_id": queued["id"]},
        )["run"]
        self.assertEqual(retried["status"], "queued")
        self.assertEqual(chat_blueprint._execute_scheduled_task_tool(
            self.database, "delete_scheduled_task", {"target": "Weekly project review"}
        )["deleted"], True)

    def test_natural_schedule_uses_model_task_tool_instead_of_keyword_shortcut(self):
        message = "Every morning at 7 AM, research AI news and prepare a briefing."
        conversation = self.client.post(
            "/api/conversations", json={"first_message": message}
        ).get_json()
        calls = []

        def fake_stream_chat(**kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                yield json.dumps({
                    "ultron_tool": "create_scheduled_task",
                    "arguments": {
                        "title": "AI news briefing",
                        "instruction": "Research AI news and prepare a briefing.",
                        "schedule_type": "daily",
                        "schedule": {"time": "07:00"},
                        "timezone": "Asia/Jakarta",
                    },
                })
            else:
                yield "Scheduled the daily AI news briefing."

        with patch("ultron.blueprints.chat.ollama.stream_chat", fake_stream_chat):
            response = self.client.post(
                f"/api/conversations/{conversation['id']}/stream",
                json={},
                buffered=True,
            )
        self.assertEqual(len(calls), 2)
        self.assertIn(b"Scheduled", response.data)
        tasks = self.client.get("/api/scheduled-tasks").get_json()["tasks"]
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["schedule"], {"time": "07:00"})
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
