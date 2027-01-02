"""Shared workspace engine tests: validation, scheduling, files, concurrency."""

import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from ultron import create_app
from ultron.services import workspace_tools


class WorkspaceEngineTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.database = str(self.root / "workspace.db")
        self.app = create_app({
            "TESTING": True, "DATABASE": self.database, "TASKS_WORKER": False,
        })

    def tearDown(self):
        self.temporary.cleanup()

    def run_tool(self, name, arguments, **kwargs):
        return workspace_tools.execute_tool(self.database, name, arguments, **kwargs)

    def test_scheduled_task_tools_run_through_shared_engine(self):
        created = self.run_tool("create_scheduled_task", {
            "title": "Project review",
            "instruction": "Review project progress",
            "schedule_type": "interval",
            "schedule": {"interval_minutes": 60},
        })["task"]
        self.assertEqual(created["timezone"], "Asia/Jakarta")
        self.assertEqual(
            len(self.run_tool("read_scheduled_tasks", {})["tasks"]), 1
        )
        self.assertEqual(
            self.run_tool("pause_scheduled_task", {"target": "Project review"})["task"]["state"],
            "paused",
        )
        updated = self.run_tool(
            "update_scheduled_task",
            {"target": "Project review", "title": "Weekly project review"},
        )["task"]
        self.assertEqual(updated["title"], "Weekly project review")
        self.assertEqual(
            self.run_tool("resume_scheduled_task", {"id": created["id"]})["task"]["state"],
            "active",
        )
        queued = self.run_tool("run_scheduled_task_now", {"id": created["id"]})["run"]
        self.assertEqual(queued["status"], "queued")
        self.assertEqual(
            self.run_tool("read_scheduled_task_runs", {
                "id": created["id"], "limit": 5,
            })["runs"][0]["id"],
            queued["id"],
        )
        self.assertEqual(
            self.run_tool("cancel_scheduled_task_run", {"id": created["id"]})["task"]
            ["latest_run"]["status"],
            "cancelled",
        )
        retried = self.run_tool("retry_scheduled_task_run", {
            "id": created["id"], "run_id": queued["id"],
        })["run"]
        self.assertEqual(retried["status"], "queued")
        self.assertTrue(self.run_tool(
            "delete_scheduled_task", {"target": "Weekly project review"}
        )["deleted"])

    def test_unknown_or_unsafe_arguments_are_rejected_before_execution(self):
        with self.assertRaisesRegex(workspace_tools.ToolError, "Unsupported argument"):
            self.run_tool("pause_scheduled_task", {"target": "Anything", "bogus": 1})
        with self.assertRaisesRegex(workspace_tools.ToolError, "Unknown workspace tool"):
            self.run_tool("not_a_tool", {})
        with self.assertRaisesRegex(workspace_tools.ToolError, "JSON object"):
            self.run_tool("read_tasks", ["not", "an", "object"])
        with self.assertRaisesRegex(workspace_tools.ToolError, "Missing argument"):
            self.run_tool("retry_scheduled_task_run", {"target": "Anything"})
        with self.assertRaisesRegex(workspace_tools.ToolError, "at least one task field"):
            self.run_tool("update_scheduled_task", {"target": "Anything"})

    def test_selector_keys_do_not_reach_handlers_when_id_is_present(self):
        note = self.run_tool("create_note", {
            "title": "Original title", "content": "Keep this",
        })["note"]
        updated = self.run_tool("update_note", {
            "id": note["id"], "target": "Original title", "content": "Changed",
        })["note"]
        self.assertEqual(updated["content"], "Changed")
        self.assertEqual(
            self.run_tool("read_note", {
                "id": note["id"], "title": "Original title",
            })["note"]["id"],
            note["id"],
        )
        document = self.run_tool("create_document", {
            "title": "Planning", "content": "Initial",
        })["document"]
        self.assertEqual(
            self.run_tool("read_document", {
                "id": document["id"], "title": "Planning",
            })["document"]["id"],
            document["id"],
        )

    def test_unexpected_handler_error_becomes_clear_tool_error(self):
        def broken(_db, _arguments):
            raise RuntimeError("boom")

        with patch.dict(
            workspace_tools._TOOL_HANDLERS, {"create_task": broken}
        ):
            with self.assertLogs(
                "ultron.services.workspace_tools", level="ERROR"
            ), self.assertRaisesRegex(
                workspace_tools.ToolError,
                "failed unexpectedly. No change was confirmed.",
            ):
                self.run_tool("create_task", {"title": "Should not save"})
        self.assertEqual(self.run_tool("read_tasks", {})["tasks"], [])

    def test_concurrent_writes_do_not_fail_or_duplicate(self):
        errors = []

        def create(index):
            try:
                workspace_tools.execute_tool(
                    self.database, "create_note",
                    {"title": f"Note {index}", "content": f"Body {index}"},
                )
            except Exception as error:  # pragma: no cover - failure detail
                errors.append(error)

        threads = [
            threading.Thread(target=create, args=(index,)) for index in range(12)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        notes = self.run_tool("read_notes", {"limit": 20})["notes"]
        self.assertEqual(len(notes), 12)
        self.assertEqual(
            sorted(note["title"] for note in notes),
            sorted(f"Note {index}" for index in range(12)),
        )

    def test_file_writes_are_atomic_and_find_files_includes_root(self):
        workspace = self.root / "workspace"
        workspace.mkdir()
        self.run_tool(
            "write_file", {"path": "app.py", "content": "print('one')\n"},
            workspace_root=str(workspace),
        )
        self.run_tool(
            "write_file", {"path": "sub/module.py", "content": "value = 1\n"},
            workspace_root=str(workspace),
        )
        edited = self.run_tool(
            "edit_file",
            {"path": "app.py", "old_text": "'one'", "new_text": "'two'"},
            workspace_root=str(workspace),
        )
        self.assertEqual(edited["replacements"], 1)
        self.assertEqual((workspace / "app.py").read_text(), "print('two')\n")
        self.assertEqual(
            [path.name for path in workspace.rglob("*.tmp")], []
        )
        found = self.run_tool(
            "find_files", {"pattern": "**/*.py"}, workspace_root=str(workspace)
        )["files"]
        self.assertEqual(sorted(found), ["app.py", "sub/module.py"])

    def test_read_only_database_lock_is_retried_once(self):
        original_connect = workspace_tools.sqlite3.connect
        calls = {"count": 0}

        class BusyConnection:
            def __init__(self, wrapped):
                self._wrapped = wrapped

            def __getattr__(self, name):
                return getattr(self._wrapped, name)

            def execute(self, *args, **kwargs):
                if args and args[0] == "PRAGMA busy_timeout = 15000":
                    return self._wrapped.execute("PRAGMA busy_timeout = 15000")
                if args and args[0] == "PRAGMA foreign_keys = ON":
                    return self._wrapped.execute("PRAGMA foreign_keys = ON")
                raise workspace_tools.sqlite3.OperationalError("database is locked")

        def busy_connect(*args, **kwargs):
            calls["count"] += 1
            if calls["count"] == 1:
                return BusyConnection(original_connect(*args, **kwargs))
            return original_connect(*args, **kwargs)

        with patch.object(workspace_tools.sqlite3, "connect", side_effect=busy_connect):
            result = self.run_tool("read_tasks", {})
        self.assertEqual(calls["count"], 2)
        self.assertEqual(result["tasks"], [])


if __name__ == "__main__":
    unittest.main()
