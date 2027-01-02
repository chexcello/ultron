"""Tests for the Ultron terminal agent and its tool implementations."""

import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from ultron import terminal_agent
from ultron import terminal_tools
from ultron.services import web_search


def _approve(command, cwd):
    return True


def _deny(command, cwd):
    return False


class ToolSchemaTests(unittest.TestCase):
    def test_every_schema_has_a_handler(self):
        names = [tool["function"]["name"] for tool in terminal_tools.TOOLS]
        self.assertEqual(len(names), len(set(names)), "tool names must be unique")
        self.assertEqual(set(names), set(terminal_tools.TOOL_HANDLERS))
        self.assertEqual(set(names), set(terminal_tools.TOOL_NAMES))

    def test_every_tool_dispatches_to_its_own_handler_individually(self):
        for name in terminal_tools.TOOL_NAMES:
            with self.subTest(tool=name):
                handler = Mock(return_value=f"ran {name}")
                with patch.dict(terminal_tools.TOOL_HANDLERS, {name: handler}):
                    result = terminal_tools.execute_tool(name, {"probe": name})
                self.assertEqual(result, f"ran {name}")
                handler.assert_called_once()
                self.assertEqual(handler.call_args.args[0], {"probe": name})

    def test_schemas_are_ollama_compatible(self):
        for tool in terminal_tools.TOOLS:
            self.assertEqual(tool["type"], "function")
            function = tool["function"]
            self.assertTrue(function["name"])
            self.assertTrue(function["description"])
            parameters = function["parameters"]
            self.assertEqual(parameters["type"], "object")
            self.assertIsInstance(parameters["properties"], dict)
            for required in parameters.get("required", []):
                self.assertIn(required, parameters["properties"])

    def test_tool_label_does_not_leak_file_contents(self):
        label = terminal_tools.tool_label(
            "write_file", {"path": "/tmp/example.py", "content": "x" * 5000}
        )
        self.assertIn("example.py", label)
        self.assertNotIn("x" * 50, label)

    def test_unknown_tool_raises(self):
        with self.assertRaises(ValueError):
            terminal_tools.execute_tool("not_a_tool", {})

    def test_git_commit_request_gets_only_required_workflow_tools(self):
        names = {
            tool["function"]["name"]
            for tool in terminal_agent._tools_for_prompt("Commit the changes")
        }
        self.assertEqual(names, {"git_status", "git_diff", "git_stage", "git_commit"})

        status_names = {
            tool["function"]["name"]
            for tool in terminal_agent._tools_for_prompt("Check the Git status of this directory")
        }
        self.assertEqual(status_names, {"git_status"})

    def test_explicit_file_paths_get_the_smallest_safe_tool_set(self):
        def names(prompt):
            return {
                tool["function"]["name"]
                for tool in terminal_agent._tools_for_prompt(prompt)
            }

        self.assertEqual(
            names("Read sample.py and summarize its purpose in one sentence."),
            {"read_file"},
        )
        self.assertEqual(
            names("Read alpha.py and beta.py"),
            {"read_file", "read_files"},
        )
        edit_tools = names("Fix the bug in src/sample.py")
        self.assertTrue({
            "read_file", "edit_file", "write_file", "undo_change",
            "git_status", "git_diff", "find_files", "search_files",
        } <= edit_tools)
        self.assertEqual(names("Delete stale.py."), {"delete_file"})
        self.assertTrue({
            "read_file", "edit_file", "write_file",
        } <= names("Remove the unused function from sample.py"))
        self.assertNotEqual(
            names("Read https://example.com/guide.py"),
            {"read_file"},
        )

    def test_generation_limits_leave_room_for_long_tool_arguments(self):
        write_tool = next(tool for tool in terminal_tools.TOOLS if tool["function"]["name"] == "write_file")
        status_tool = next(tool for tool in terminal_tools.TOOLS if tool["function"]["name"] == "git_status")
        commit_tools = [
            tool for tool in terminal_tools.TOOLS
            if tool["function"]["name"] in {"git_status", "git_diff", "git_stage", "git_commit"}
        ]
        system_info_tool = next(
            tool for tool in terminal_tools.TOOLS
            if tool["function"]["name"] == "system_info"
        )
        self.assertEqual(terminal_agent._prediction_limit([status_tool]), 1024)
        self.assertEqual(terminal_agent._prediction_limit([write_tool]), 4096)
        self.assertEqual(terminal_agent._prediction_limit(commit_tools), 1024)
        self.assertEqual(terminal_agent._prediction_limit([system_info_tool]), 1024)
        self.assertEqual(terminal_agent._prediction_limit([]), 2048)
        # Reasoning tokens share the budget, so thinking mode gets more room.
        self.assertEqual(terminal_agent._prediction_limit([status_tool], thinking=True), 3072)

    def test_fast_commit_request_extracts_message_and_skips_complex_requests(self):
        self.assertEqual(
            terminal_agent._fast_commit_message(
                'Commit all current changes with the message "fix startup"'
            ),
            "fix startup",
        )
        self.assertEqual(
            terminal_agent._fast_commit_message("Commit these changes"),
            "Update project files",
        )
        self.assertIsNone(
            terminal_agent._fast_commit_message(
                'Commit all current changes after tests pass with message "fix startup"'
            )
        )


class ToolkitTestCase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name).resolve()
        self.old_cwd = Path.cwd()
        os.chdir(self.root)

    def tearDown(self):
        os.chdir(self.old_cwd)
        self.temporary.cleanup()

    def call(self, name, args=None, confirm=None):
        return terminal_tools.execute_tool(name, args or {}, confirm_command=confirm)

    def write(self, relative, text):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path


class FileToolTests(ToolkitTestCase):
    def test_model_path_and_array_string_arguments_are_normalized(self):
        self.assertEqual(terminal_tools._resolve_path('."'), self.root)
        self.assertEqual(terminal_tools._clean_path_text('."'), ".")
        self.assertEqual(terminal_tools._clean_path_text('.".'), ".")
        self.assertEqual(terminal_tools._arg_list({"paths": "['probe.txt']"}, "paths"), ["probe.txt"])
        self.assertEqual(terminal_tools._arg_list({"paths": '["a.txt", "b.txt"]'}, "paths"), ["a.txt", "b.txt"])

    def test_list_directory_and_tree(self):
        self.write("src/app.py", "print('hi')\n")
        self.write(".hidden", "secret\n")
        (self.root / "src" / "nested").mkdir()
        listing = self.call("list_directory", {"path": ".", "long": True})
        self.assertIn("src", listing)
        self.assertIn(".hidden", listing)
        self.assertIn("[dir]", listing)
        tree = self.call("tree", {"path": ".", "depth": 3, "include_hidden": True})
        self.assertIn("app.py", tree)
        self.assertIn("nested", tree)

    def test_read_file_line_range(self):
        self.write("lines.txt", "one\ntwo\nthree\nfour\n")
        body = self.call("read_file", {"path": "lines.txt", "start_line": 2, "end_line": 3})
        self.assertIn("2: two", body)
        self.assertIn("3: three", body)
        self.assertNotIn("1: one", body)

    def test_read_files_reports_missing_files(self):
        self.write("a.txt", "alpha")
        output = self.call("read_files", {"paths": ["a.txt", "missing.txt"]})
        self.assertIn("alpha", output)
        self.assertIn("error", output)

    def test_write_edit_and_undo_round_trip(self):
        self.call("write_file", {"path": "notes/todo.txt", "content": "first\n"})
        self.assertEqual((self.root / "notes" / "todo.txt").read_text(), "first\n")
        self.call("edit_file", {"path": "notes/todo.txt", "old_text": "first", "new_text": "second"})
        self.assertEqual((self.root / "notes" / "todo.txt").read_text(), "second\n")
        self.call("undo_change", {})
        self.assertEqual((self.root / "notes" / "todo.txt").read_text(), "first\n")
        self.call("undo_change", {})
        self.assertFalse((self.root / "notes" / "todo.txt").exists())

    def test_edit_file_requires_unique_match(self):
        self.write("dupe.txt", "same\nsame\n")
        with self.assertRaises(ValueError):
            self.call("edit_file", {"path": "dupe.txt", "old_text": "same", "new_text": "other"})
        self.call(
            "edit_file",
            {"path": "dupe.txt", "old_text": "same", "new_text": "other", "replace_all": True},
        )
        self.assertEqual((self.root / "dupe.txt").read_text(), "other\nother\n")

    def test_edit_file_regex(self):
        self.write("numbers.txt", "a1 b2 c3\n")
        self.call(
            "edit_file",
            {
                "path": "numbers.txt",
                "old_text": r"[abc](\d)",
                "new_text": r"n\1",
                "regex": True,
                "replace_all": True,
            },
        )
        self.assertEqual((self.root / "numbers.txt").read_text(), "n1 n2 n3\n")

    def test_write_file_append(self):
        self.call("write_file", {"path": "log.txt", "content": "one\n"})
        self.call("write_file", {"path": "log.txt", "content": "two\n", "append": True})
        self.assertEqual((self.root / "log.txt").read_text(), "one\ntwo\n")

    def test_search_and_find(self):
        self.write("pkg/module.py", "def alpha():\n    return 'needle'\n")
        self.write("pkg/other.txt", "needle\n")
        found = self.call("search_files", {"query": "needle"})
        self.assertIn("module.py", found)
        self.assertIn("other.txt", found)
        files = self.call("find_files", {"pattern": "*.py"})
        self.assertIn("module.py", files)
        self.assertNotIn("other.txt", files)

    def test_file_info_checksum_and_diff(self):
        path = self.write("data.txt", "alpha\n")
        info = self.call("get_file_info", {"path": "data.txt"})
        self.assertIn("Path:", info)
        self.assertIn("Lines: 1", info)
        digest = self.call("checksum_file", {"path": "data.txt", "algorithm": "sha256"})
        self.assertRegex(digest, r"^sha256 [0-9a-f]{64}  ")
        self.write("copy.txt", "alpha\nbeta\n")
        diff = self.call("diff_files", {"path_a": "data.txt", "path_b": "copy.txt"})
        self.assertIn("+beta", diff)
        self.assertIn("data.txt", diff)
        self.assertTrue(path.exists())

    def test_move_copy_delete_with_approval(self):
        self.write("one.txt", "hello\n")
        self.call("create_directory", {"path": "archive"})
        self.call("copy_file", {"source": "one.txt", "destination": "two.txt"})
        self.call("move_file", {"source": "two.txt", "destination": "archive/two.txt"})
        self.assertTrue((self.root / "archive" / "two.txt").exists())
        denied = self.call("delete_file", {"path": "one.txt"}, confirm=_deny)
        self.assertIn("cancelled", denied)
        self.assertTrue((self.root / "one.txt").exists())
        self.call("delete_file", {"path": "one.txt"}, confirm=_approve)
        self.assertFalse((self.root / "one.txt").exists())
        self.call("delete_directory", {"path": "archive", "recursive": True}, confirm=_approve)
        self.assertFalse((self.root / "archive").exists())

    def test_copy_without_recursive_rejects_directory(self):
        (self.root / "folder").mkdir()
        with self.assertRaises(ValueError):
            self.call("copy_file", {"source": "folder", "destination": "other"})

    def test_binary_file_is_rejected(self):
        (self.root / "blob.bin").write_bytes(b"\x00\x01\x02")
        with self.assertRaises(ValueError):
            self.call("read_file", {"path": "blob.bin"})


class GitToolTests(ToolkitTestCase):
    def setUp(self):
        super().setUp()
        self.git("init")
        self.git("config", "user.email", "agent@example.com")
        self.git("config", "user.name", "Ultron Test")
        self.write("tracked.txt", "first\n")
        self.git("add", "tracked.txt")
        self.git("commit", "-m", "initial")

    def git(self, *arguments):
        result = subprocess.run(
            ["git", *arguments], cwd=self.root, text=True, capture_output=True
        )
        if result.returncode != 0:
            self.fail(result.stderr or result.stdout)
        return result.stdout

    def test_status_diff_and_log(self):
        self.write("tracked.txt", "second\n")
        status = self.call("git_status")
        self.assertIn("tracked.txt", status)
        diff = self.call("git_diff")
        self.assertIn("+second", diff)
        log = self.call("git_log")
        self.assertIn("initial", log)

    def test_stage_commit_unstage_and_show(self):
        self.write("new.txt", "content\n")
        self.call("git_stage", {"all": True}, confirm=_approve)
        self.assertIn("new.txt", self.call("git_status"))
        self.call("git_commit", {"message": "add new file"}, confirm=_approve)
        log = self.call("git_log", {"limit": 5})
        self.assertIn("add new file", log)
        show = self.call("git_show", {"ref": "HEAD", "stat": True})
        self.assertIn("new.txt", show)
        self.call("git_commit", {"message": "denied"}, confirm=_deny)
        self.assertEqual(len(self.git("log", "--oneline").splitlines()), 2)

    def test_remaining_git_tools(self):
        self.assertEqual(self.call("git_remote"), "No remotes configured.")
        self.write("new.txt", "new\n")
        self.call("git_stage", {"paths": ["new.txt"]}, confirm=_approve)
        self.call("git_unstage", {"paths": ["new.txt"]}, confirm=_approve)
        with patch.object(terminal_tools, "_git", return_value="ok") as git_call:
            self.assertEqual(self.call("git_fetch", {"remote": "origin", "prune": True}, confirm=_approve), "ok")
            self.assertEqual(self.call("git_pull", {"remote": "origin", "branch": "main", "rebase": True}, confirm=_approve), "ok")
            self.assertEqual(self.call("git_push", {"remote": "origin", "branch": "main", "force": True, "set_upstream": True}, confirm=_approve), "ok")
            self.assertEqual(self.call("git_merge", {"branch": "feature", "no_ff": True, "message": "merge"}, confirm=_approve), "ok")
        self.assertEqual(git_call.call_args_list[0].args[1], ["fetch", "--prune", "origin"])
        self.assertEqual(git_call.call_args_list[1].args[1], ["pull", "--rebase", "origin", "main"])
        self.assertEqual(git_call.call_args_list[2].args[1], ["push", "--force-with-lease", "-u", "origin", "main"])
        self.assertEqual(git_call.call_args_list[3].args[1], ["merge", "--no-ff", "-m", "merge", "feature"])

    def test_git_branch_and_tag_switch_delete_paths(self):
        original = self.git("branch", "--show-current").strip()
        self.call("git_branch", {"action": "create", "name": "temporary"}, confirm=_approve)
        self.call("git_branch", {"action": "switch", "name": "temporary"}, confirm=_approve)
        self.call("git_branch", {"action": "switch", "name": original}, confirm=_approve)
        self.call("git_branch", {"action": "delete", "name": "temporary"}, confirm=_approve)
        self.call("git_tag", {"action": "create", "name": "temporary-tag"}, confirm=_approve)
        self.call("git_tag", {"action": "delete", "name": "temporary-tag"}, confirm=_approve)

    def test_git_stash_show_apply_and_drop(self):
        self.write("tracked.txt", "changed\n")
        self.call("git_stash", {"action": "push", "message": "test stash"}, confirm=_approve)
        self.assertIn("tracked.txt", self.call("git_stash", {"action": "show"}))
        self.call("git_stash", {"action": "apply"}, confirm=_approve)
        self.call("git_stash", {"action": "drop"}, confirm=_approve)

    def test_explicit_all_commit_runs_without_model_round_trips(self):
        self.write("tracked.txt", "updated\n")
        events = []
        agent = terminal_agent.TerminalAgent(
            "http://localhost:11434", "test-model",
            on_event=lambda kind, text: events.append((kind, text)),
        )
        agent.confirm_command = _approve
        with patch.object(terminal_agent, "_request") as request:
            agent.ask('Commit all current changes with the message "fast path test"')

        request.assert_not_called()
        self.assertEqual(
            [text.split(" in ")[0] for kind, text in events if kind == "tool"],
            ["Using git status", "Using git stage", "Using git diff", "Using git commit"],
        )
        self.assertIn("fast path test", self.git("log", "-1", "--pretty=%s"))
        self.assertEqual(self.git("status", "--porcelain").strip(), "")

    def test_explicit_all_commit_stops_when_stage_is_denied(self):
        self.write("tracked.txt", "updated\n")
        events = []
        agent = terminal_agent.TerminalAgent(
            "http://localhost:11434", "test-model",
            on_event=lambda kind, text: events.append((kind, text)),
        )
        agent.confirm_command = _deny
        with patch.object(terminal_agent, "_request") as request:
            agent.ask('Commit all current changes with the message "denied test"')

        request.assert_not_called()
        self.assertIn("cancelled", agent.messages[-1]["content"].casefold())
        self.assertEqual(len(self.git("log", "--oneline").splitlines()), 1)
        self.assertIn("M tracked.txt", self.git("status", "--short"))

    def test_commit_changes_without_message_uses_fast_fallback(self):
        self.write("tracked.txt", "updated\n")
        agent = terminal_agent.TerminalAgent("http://localhost:11434", "test-model")
        agent.confirm_command = _approve
        with patch.object(terminal_agent, "_request") as request:
            agent.ask("Commit these changes")
        request.assert_not_called()
        self.assertIn("Update project files", self.git("log", "-1", "--pretty=%s"))
        self.assertEqual(self.git("status", "--porcelain").strip(), "")

    def test_branch_stash_tag_and_blame(self):
        self.call("git_branch", {"action": "create", "name": "feature"}, confirm=_approve)
        self.assertIn("feature", self.call("git_branch", {"action": "list"}))
        self.assertIn("feature", self.call("git_branch", {"action": "current"}))
        blame = self.call("git_blame", {"file": "tracked.txt"})
        self.assertIn("Ultron Test", blame)
        self.write("tracked.txt", "dirty\n")
        self.call("git_stash", {"action": "push", "message": "wip"}, confirm=_approve)
        self.assertEqual((self.root / "tracked.txt").read_text(), "first\n")
        self.assertIn("wip", self.call("git_stash", {"action": "list"}))
        self.call("git_stash", {"action": "pop"}, confirm=_approve)
        self.assertEqual((self.root / "tracked.txt").read_text(), "dirty\n")
        self.call("git_tag", {"action": "create", "name": "v1"}, confirm=_approve)
        self.assertIn("v1", self.call("git_tag", {"action": "list"}))
        self.call("git_restore", {"paths": ["tracked.txt"]}, confirm=_approve)
        self.assertEqual((self.root / "tracked.txt").read_text(), "first\n")


class ShellToolTests(ToolkitTestCase):
    def test_run_command_requires_approval(self):
        denied = self.call("run_command", {"command": "echo hidden"}, confirm=_deny)
        self.assertIn("denied", denied)
        allowed = self.call("run_command", {"command": "echo hello"}, confirm=_approve)
        self.assertIn("Exit code: 0", allowed)
        self.assertIn("hello", allowed)

    def test_run_command_reports_failure(self):
        output = self.call("run_command", {"command": "exit 3"}, confirm=_approve)
        self.assertIn("Exit code: 3", output)

    def test_run_command_timeout_is_bounded(self):
        with self.assertRaises(TimeoutError):
            self.call("run_command", {"command": "sleep 5", "timeout": 1}, confirm=_approve)

    def test_background_process_lifecycle(self):
        started = self.call(
            "start_process", {"command": "echo started; sleep 30"}, confirm=_approve
        )
        identifier = int(started.split("Started process ")[1].split(" ")[0])
        deadline = time.time() + 5
        status = ""
        while time.time() < deadline:
            status = self.call("process_status", {"id": identifier})
            if "started" in status:
                break
            time.sleep(0.1)
        self.assertIn("running", status)
        self.assertIn("started", status)
        self.assertIn(str(identifier), self.call("process_list"))
        self.call("stop_process", {"id": identifier}, confirm=_approve)
        self.assertIn("exited", self.call("process_status", {"id": identifier}))

    def test_system_environment_and_which(self):
        info = self.call("system_info")
        self.assertIn("OS:", info)
        self.assertIn("Python:", info)
        usage = self.call("disk_usage", {"path": "."})
        self.assertIn("Free:", usage)
        with patch.dict(os.environ, {"MY_SECRET_TOKEN": "super-secret-value"}):
            masked = self.call("environment_info", {"name": "MY_SECRET_TOKEN"})
            self.assertIn("hidden", masked)
            self.assertNotIn("super-secret-value", masked)
            revealed = self.call("environment_info", {"name": "MY_SECRET_TOKEN", "reveal": True})
            self.assertIn("super-secret-value", revealed)
        self.assertIn("python", self.call("which_command", {"command": "python"}).casefold())


class ProjectToolTests(ToolkitTestCase):
    def test_project_overview_and_stats(self):
        self.write("app.py", "print('hello')\n")
        self.write("web/app.js", "console.log('hi');\n")
        (self.root / "package.json").write_text(
            json.dumps({"scripts": {"test": "node test.js"}}), encoding="utf-8"
        )
        overview = self.call("project_overview", {"path": "."})
        self.assertIn("Files:", overview)
        self.assertIn("package.json", overview)
        self.assertIn("npm test", overview)
        stats = self.call("code_stats", {"path": "."})
        self.assertIn(".py", stats)
        self.assertIn(".js", stats)

    def test_find_todos(self):
        self.write("app.py", "# TODO: fix this\n# FIXME: and this\n")
        found = self.call("find_todos", {"path": "."})
        self.assertIn("TODO", found)
        self.assertIn("FIXME", found)
        self.assertEqual(self.call("find_todos", {"path": ".", "tags": ["NOPE"]}), "No TODO-style comments found.")

    def test_python_check_reports_syntax_errors(self):
        self.write("good.py", "value = 1\n")
        healthy = self.call("python_check", {"path": "good.py"})
        self.assertIn("compile successfully", healthy)
        self.write("bad.py", "def broken(:\n")
        broken = self.call("python_check", {"path": "bad.py"})
        self.assertIn("bad.py", broken)
        self.assertIn("problem", broken)

    def test_run_tests_with_explicit_command(self):
        output = self.call("run_tests", {"command": "echo tests-ok"}, confirm=_approve)
        self.assertIn("tests-ok", output)


class WebToolTests(ToolkitTestCase):
    def test_web_search_formats_results(self):
        fake = {
            "ok": True,
            "results": [
                {"title": "Example", "url": "https://example.com", "snippet": "An example."}
            ],
        }
        with patch.object(web_search, "search", return_value=fake):
            output = self.call("web_search", {"query": "example"})
        self.assertIn("Example", output)
        self.assertIn("https://example.com", output)

    def test_web_search_failure_is_reported(self):
        fake = {"ok": False, "error": "Internet connection is unavailable."}
        with patch.object(web_search, "search", return_value=fake):
            output = self.call("web_search", {"query": "offline"})
        self.assertIn("unavailable", output)

    def test_fetch_webpage_passes_max_chars(self):
        fake = {"ok": True, "text": "page text"}
        with patch.object(web_search, "fetch_page_text", return_value=fake) as mocked:
            output = self.call("fetch_webpage", {"url": "https://example.com", "max_chars": 900})
        self.assertEqual(output, "page text")
        mocked.assert_called_once_with("https://example.com", max_chars=900)

    def test_fetch_webpage_invalid_url(self):
        result = self.call("fetch_webpage", {"url": "not-a-url"})
        self.assertIn("Invalid", result)

    def test_http_request_rejects_bad_url(self):
        with self.assertRaises(ValueError):
            self.call("http_request", {"url": "ftp://example.com"})

    def test_http_request_get_and_approval_for_post(self):
        class FakeResponse:
            status = 200
            reason = "OK"
            headers = {"Content-Type": "application/json"}

            def read(self, amount=-1):
                return b'{"ok":true}'

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        with patch.object(terminal_tools.urlrequest, "urlopen", return_value=FakeResponse()) as open_url:
            result = self.call("http_request", {"url": "https://example.com/api"})
            denied = self.call(
                "http_request", {"url": "https://example.com/api", "method": "POST", "json_body": {"ok": True}},
                confirm=_deny,
            )
        self.assertIn("HTTP 200 OK", result)
        self.assertIn('"ok":true', result)
        self.assertIn("denied", denied)
        open_url.assert_called_once()

    def test_download_file_success(self):
        class FakeResponse:
            def __init__(self):
                self.chunks = iter([b"downloaded", b""])

            def read(self, amount=-1):
                return next(self.chunks)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        with patch.object(terminal_tools.urlrequest, "urlopen", return_value=FakeResponse()):
            result = self.call("download_file", {"url": "https://example.com/file", "path": "target.bin"})
        self.assertIn("Downloaded", result)
        self.assertEqual((self.root / "target.bin").read_bytes(), b"downloaded")

    def test_download_file_overwrites_only_with_approval(self):
        self.write("target.bin", "existing")
        with self.assertRaises(ValueError):
            self.call("download_file", {"url": "https://example.com/file", "path": "target.bin"})
        self.assertEqual((self.root / "target.bin").read_text(), "existing")


class FetchPageTextTests(unittest.TestCase):
    def test_http_error_is_not_masked_by_url_error(self):
        from urllib.error import HTTPError

        error = HTTPError("https://example.com", 404, "Not Found", {}, None)
        with patch.object(web_search.urlrequest, "urlopen", side_effect=error):
            result = web_search.fetch_page_text("https://example.com")
        self.assertFalse(result["ok"])
        self.assertIn("HTTP 404", result["error"])

    def test_fetch_page_text_truncates_to_max_chars(self):
        class FakeResponse:
            headers = {"Content-Type": "text/html"}

            def read(self, amount=-1):
                return ("<p>" + "word " * 500 + "</p>").encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        with patch.object(web_search.urlrequest, "urlopen", return_value=FakeResponse()):
            result = web_search.fetch_page_text("https://example.com", max_chars=500)
        self.assertTrue(result["ok"])
        self.assertLessEqual(len(result["text"]), 500 + len("… [truncated]"))


class AgentTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name).resolve()
        self.old_cwd = Path.cwd()
        os.chdir(self.root)
        self.agent = terminal_agent.TerminalAgent(
            "http://localhost:11434", "test-model", use_router=False
        )

    def tearDown(self):
        os.chdir(self.old_cwd)
        self.temporary.cleanup()

    def test_system_prompt_mentions_working_directory(self):
        self.assertIn(str(self.root), self.agent.messages[0]["content"])

    def test_clear_and_compact(self):
        for index in range(6):
            self.agent.messages.append({"role": "user", "content": f"question {index}"})
            self.agent.messages.append({"role": "assistant", "content": f"answer {index}"})
        removed = self.agent.compact(keep=4)
        self.assertGreater(removed, 0)
        self.assertEqual(self.agent.messages[0]["role"], "system")
        self.assertLessEqual(len(self.agent.messages), 5)
        self.agent.clear()
        self.assertEqual(len(self.agent.messages), 1)

    def test_discard_cancelled_turn_drops_partial_messages(self):
        self.agent.messages.append({"role": "user", "content": "hello"})
        self.agent.messages.append({"role": "assistant", "content": "partial"})
        self.agent.discard_cancelled_turn()
        self.assertEqual(len(self.agent.messages), 1)

    def test_repeated_tool_call_runs_once_then_forces_answer(self):
        tool_call = {
            "type": "function",
            "function": {"name": "git_status", "arguments": {"path": str(self.root)}},
        }
        responses = [
            {"message": {"content": "", "tool_calls": [tool_call]}},
            {"message": {"content": "", "tool_calls": [tool_call]}},
            {"message": {"content": "The working tree is clean.", "tool_calls": []}},
        ]
        tool_requests = []

        def fake_request(*args, **kwargs):
            tool_requests.append(kwargs.get("tools"))
            return responses.pop(0)

        with (
            patch.object(terminal_agent, "_request", side_effect=fake_request),
            patch.object(terminal_agent, "_tool", return_value="Working tree clean.") as run_tool,
        ):
            self.agent.ask("Check the Git status of this directory")

        run_tool.assert_called_once()
        self.assertEqual(len(tool_requests), 3)
        self.assertEqual(tool_requests[-1], [])
        self.assertIn("The working tree is clean.", self.agent.messages[-1]["content"])

    def test_successful_commit_is_not_repeated_with_different_defaults(self):
        responses = [
            {"message": {"content": "", "tool_calls": [{
                "function": {"name": "git_commit", "arguments": {"message": "finish"}},
            }]}},
            {"message": {"content": "", "tool_calls": [{
                "function": {"name": "git_commit", "arguments": {"message": "finish", "path": "."}},
            }]}},
            {"message": {"content": "Committed the changes.", "tool_calls": []}},
        ]
        tools_sent = []

        def fake_request(*args, **kwargs):
            tools_sent.append(kwargs.get("tools"))
            return responses.pop(0)

        with (
            patch.object(terminal_agent, "_request", side_effect=fake_request),
            patch.object(terminal_agent, "_tool", return_value="[main abc123] finish") as run_tool,
        ):
            self.agent.ask("Commit all current changes after reviewing the staged diff")

        run_tool.assert_called_once()
        self.assertEqual(len(tools_sent), 3)
        self.assertEqual(tools_sent[-1], [])

    def test_local_commands(self):
        handled, kind, message, exit_now = terminal_agent._handle_local_command(
            self.agent, "/status"
        )
        self.assertTrue(handled)
        self.assertEqual(kind, "status")
        self.assertIn("test-model", message)
        self.assertFalse(exit_now)

        handled, kind, message, exit_now = terminal_agent._handle_local_command(
            self.agent, "/tools"
        )
        self.assertIn("52", message)

        handled, kind, message, exit_now = terminal_agent._handle_local_command(
            self.agent, "/model next-model"
        )
        self.assertEqual(self.agent.model, "next-model")

        handled, kind, message, exit_now = terminal_agent._handle_local_command(
            self.agent, "/bogus"
        )
        self.assertEqual(kind, "error")
        self.assertIn("Unknown command", message)

        handled, kind, message, exit_now = terminal_agent._handle_local_command(
            self.agent, "/quit"
        )
        self.assertTrue(exit_now)

    def test_think_command_toggles_state(self):
        self.assertFalse(self.agent.thinking)
        handled, kind, message, _ = terminal_agent._handle_local_command(self.agent, "/think")
        self.assertTrue(handled)
        self.assertEqual(kind, "status")
        self.assertTrue(self.agent.thinking)
        self.assertIn("on", message)

        _, kind, _, _ = terminal_agent._handle_local_command(self.agent, "/think off")
        self.assertEqual(kind, "status")
        self.assertFalse(self.agent.thinking)

        _, kind, _, _ = terminal_agent._handle_local_command(self.agent, "/think maybe")
        self.assertEqual(kind, "error")

    def test_request_includes_thinking_temperature_and_keep_alive(self):
        class FakeResponse:
            def __iter__(self):
                return iter([b'{"message":{"content":"ok"},"done":true}\n'])

            def close(self):
                pass

        captured = []

        def fake_urlopen(request, timeout=None):
            captured.append(json.loads(request.data))
            return FakeResponse()

        with patch.object(terminal_agent.urlrequest, "urlopen", side_effect=fake_urlopen):
            terminal_agent._request(
                "http://localhost:11434", "test-model",
                [{"role": "user", "content": "hi"}], thinking=False,
            )
            terminal_agent._request(
                "http://localhost:11434", "test-model",
                [{"role": "user", "content": "hi"}], thinking=True,
            )
        self.assertEqual([item["think"] for item in captured], [False, True])
        self.assertEqual(captured[0]["options"]["temperature"], 0.3)
        self.assertEqual(captured[0]["options"]["num_predict"], 4096)
        self.assertEqual(captured[0]["keep_alive"], "30m")

    def test_request_reports_stream_stages_and_honors_context_override(self):
        events = [
            {"message": {"thinking": "Reasoning."}},
            {"message": {"content": "Answer."}},
            {"message": {"tool_calls": [{
                "index": 0,
                "function": {"name": "read_file", "arguments": {"path": "a.py"}},
            }]}},
            {
                "done": True,
                "done_reason": "stop",
                "prompt_eval_count": 42,
                "prompt_eval_duration": 2_000_000,
                "eval_count": 5,
                "eval_duration": 1_000_000,
            },
        ]

        class FakeResponse:
            def __init__(self):
                self.data = b"".join(
                    (json.dumps(event) + "\n").encode("utf-8") for event in events
                )

            def read(self, size):
                result, self.data = self.data[:size], self.data[size:]
                return result

            def readline(self):
                newline = self.data.find(b"\n")
                if newline < 0:
                    result, self.data = self.data, b""
                    return result
                result, self.data = self.data[:newline + 1], self.data[newline + 1:]
                return result

            def __iter__(self):
                return self

            def __next__(self):
                line = self.readline()
                if not line:
                    raise StopIteration
                return line

            def close(self):
                pass

        captured = {}
        timing_events = []

        def fake_urlopen(request, timeout=None):
            captured.update(json.loads(request.data))
            return FakeResponse()

        with patch.object(terminal_agent.urlrequest, "urlopen", side_effect=fake_urlopen):
            response = terminal_agent._request(
                "http://localhost:11434",
                "test-model",
                [{"role": "user", "content": "Inspect a.py"}],
                thinking=True,
                tools=terminal_tools.TOOLS[:1],
                num_ctx=4096,
                metrics_callback=lambda event, values: timing_events.append(event),
            )

        self.assertEqual(captured["options"]["num_ctx"], 4096)
        self.assertEqual(captured["think"], True)
        self.assertEqual(response["message"]["tool_calls"][0]["function"]["name"], "read_file")
        self.assertTrue({
            "ollama_request_started",
            "ollama_response_headers",
            "first_response_byte",
            "first_thinking_token",
            "first_answer_token",
            "first_tool_call",
            "ollama_generation_metrics",
            "model_response_complete",
        } <= set(timing_events))

    def test_cancellation_interrupts_a_blocked_response_open(self):
        request_started = threading.Event()
        release_request = threading.Event()
        cancel_event = threading.Event()
        result = []

        class FakeResponse:
            def close(self):
                pass

        def blocked_open(*_args, **_kwargs):
            request_started.set()
            release_request.wait(2)
            return FakeResponse()

        def run_request():
            try:
                terminal_agent._request(
                    "http://localhost:11434",
                    "test-model",
                    [{"role": "user", "content": "hello"}],
                    cancel_event=cancel_event,
                )
            except Exception as error:
                result.append(error)

        with patch.object(terminal_agent.urlrequest, "urlopen", side_effect=blocked_open):
            worker = threading.Thread(target=run_request)
            worker.start()
            self.assertTrue(request_started.wait(1))
            cancelled_at = time.perf_counter()
            cancel_event.set()
            worker.join(0.2)
            cancel_latency = time.perf_counter() - cancelled_at
            release_request.set()
            worker.join(1)

        self.assertFalse(worker.is_alive())
        self.assertLess(cancel_latency, 0.2)
        self.assertIsInstance(result[0], terminal_agent.AgentCancelled)

    def test_assistant_chunks_are_forwarded_without_character_delay(self):
        events = []
        self.agent.on_event = lambda kind, text: events.append((kind, text))
        with patch.object(terminal_agent.time, "sleep") as sleep:
            self.agent.emit("assistant", "This is one streamed chunk.")
        self.assertEqual(events, [("assistant", "This is one streamed chunk.")])
        sleep.assert_not_called()

    def test_turn_metrics_capture_model_and_tool_lifecycle(self):
        tool_call = {
            "type": "function",
            "function": {"name": "read_file", "arguments": {"path": "a.py"}},
        }
        responses = [
            {"message": {"content": "", "tool_calls": [tool_call]}},
            {"message": {"content": "Done.", "tool_calls": []}},
        ]

        def fake_request(*args, **kwargs):
            callback = kwargs["metrics_callback"]
            callback("first_response_byte", {"elapsed_ms": 1})
            if len(responses) == 2:
                callback("first_tool_call", {"elapsed_ms": 2})
            else:
                callback("first_answer_token", {"elapsed_ms": 3})
                args[3]("assistant", "Done.")
            return responses.pop(0)

        self.agent.prepare_request()
        with (
            patch.object(terminal_agent, "_request", side_effect=fake_request),
            patch.object(terminal_agent, "_tool", return_value="file contents"),
            patch("builtins.print"),
        ):
            self.agent.ask("Read a.py")

        self.assertEqual(self.agent.last_metrics["user_input_received_ms"], 0)
        self.assertEqual(self.agent.last_metrics["model_round_count"], 2)
        self.assertEqual(self.agent.last_metrics["tool_call_count"], 1)
        self.assertEqual(self.agent.last_metrics["tool_executions"][0]["name"], "read_file")
        self.assertIn("system_prompt_construction_ms", self.agent.last_metrics)
        self.assertIn("tool_selection_ms", self.agent.last_metrics)
        self.assertIn("first_tool_call_ms", self.agent.last_metrics)
        self.assertIn("first_model_answer_token_ms", self.agent.last_metrics)
        self.assertIn(
            "tool_to_next_model_response_ms",
            self.agent.last_metrics["model_rounds"][1],
        )

    def test_independent_read_only_tool_calls_run_in_parallel(self):
        barrier = threading.Barrier(2)
        calls = [
            {"type": "function", "function": {
                "name": "read_file", "arguments": {"path": "a.py"},
            }},
            {"type": "function", "function": {
                "name": "git_status", "arguments": {"path": "."},
            }},
        ]
        responses = [
            {"message": {"content": "", "tool_calls": calls}},
            {"message": {"content": "Both checks are complete.", "tool_calls": []}},
        ]

        def fake_tool(name, *_args):
            barrier.wait(timeout=1)
            return f"{name} result"

        with (
            patch.object(terminal_agent, "_request", side_effect=lambda *a, **k: responses.pop(0)),
            patch.object(terminal_agent, "_tool", side_effect=fake_tool),
            patch("builtins.print"),
        ):
            self.agent.ask("Read a.py and check git status")

        tool_results = [
            message["content"] for message in self.agent.messages
            if message.get("role") == "tool"
        ]
        self.assertEqual(tool_results, ["read_file result", "git_status result"])

    def test_mutating_tool_calls_remain_sequential(self):
        calls = [
            {"type": "function", "function": {
                "name": "write_file", "arguments": {"path": "a.py", "content": "new"},
            }},
            {"type": "function", "function": {
                "name": "edit_file", "arguments": {"path": "a.py", "old_text": "old", "new_text": "new"},
            }},
        ]
        responses = [
            {"message": {"content": "", "tool_calls": calls}},
            {"message": {"content": "Updated the file.", "tool_calls": []}},
        ]
        execution_order = []

        def fake_tool(name, *_args):
            execution_order.append(name)
            return name

        with (
            patch.object(terminal_agent, "_request", side_effect=lambda *a, **k: responses.pop(0)),
            patch.object(terminal_agent, "_tool", side_effect=fake_tool),
            patch("builtins.print"),
        ):
            self.agent.ask("Write the file, then edit it")

        self.assertEqual(execution_order, ["write_file", "edit_file"])

    def test_cwd_command_changes_directory(self):
        target = self.root / "sub"
        target.mkdir()
        handled, kind, message, _ = terminal_agent._handle_local_command(
            self.agent, f"/cwd {target}"
        )
        self.assertEqual(kind, "status")
        self.assertEqual(Path.cwd(), target)
        self.assertIn(str(target), self.agent.messages[0]["content"])

    def test_save_transcript(self):
        self.agent.messages.append({"role": "user", "content": "remember this"})
        result = terminal_agent._save_transcript(self.agent, "transcript.json")
        self.assertIn("Saved", result)
        payload = json.loads((self.root / "transcript.json").read_text(encoding="utf-8"))
        self.assertEqual(payload["model"], "test-model")
        self.assertEqual(payload["messages"][-1]["content"], "remember this")

    def test_request_stops_before_network_when_cancelled(self):
        cancel_event = threading.Event()
        cancel_event.set()
        with self.assertRaises(terminal_agent.AgentCancelled):
            terminal_agent._request(
                "http://localhost:11434", "test", [{"role": "user", "content": "hi"}],
                cancel_event=cancel_event,
            )

    def test_tui_puts_two_blank_lines_between_text_and_tools(self):
        snapshot = [
            ("user", "make a calculator"),
            ("thinking", ""),
            ("assistant", "I'll create a calculator. Let me check the project.\n"),
            ("tool", "Reviewing project /home/me"),
            ("tool", "Exploring /home/me"),
        ]
        rows = terminal_agent._transcript_rows(snapshot, 200)
        tail = [(row_type, content) for row_type, _, content, _ in rows[-5:]]
        self.assertEqual(tail, [
            ("body", "I'll create a calculator. Let me check the project."),
            ("gap", ""),
            ("gap", ""),
            ("body", "Reviewing project /home/me"),
            ("body", "Exploring /home/me"),
        ])

    def test_tui_renders_markdown_blocks_and_inline_styles(self):
        rows = terminal_agent._assistant_markdown_rows(
            "# Heading\n**bold** and *italic* `code` [site](https://example.com)\n"
            "- list item\n```python\nprint('hi')\n```",
            100,
        )
        self.assertEqual(rows[0][:2], ("body", "Heading"))
        self.assertEqual(rows[1][:2], ("body", "bold and italic code site <https://example.com>"))
        styles = {
            text: row_styles
            for _row_type, _content, spans in rows[:2]
            for text, row_styles in spans
        }
        self.assertIn("bold", styles["bold"])
        self.assertIn("italic", styles["italic"])
        self.assertIn("code", styles["code"])
        self.assertIn("link", styles["site <https://example.com>"])
        self.assertIn("list item", rows[2][1])
        self.assertEqual(rows[3][:2], ("code_label", "python"))
        self.assertEqual(rows[4][:2], ("body", "print('hi')"))
        self.assertTrue(all("code_block" in styles for _text, styles in rows[4][2]))

    def test_tui_markdown_wraps_long_lines_without_losing_style(self):
        rows = terminal_agent._assistant_markdown_rows("**hello big world**", 10)
        self.assertEqual([content for _kind, content, _spans in rows], ["hello big", "world"])
        self.assertTrue(all(
            "bold" in styles
            for _kind, _content, spans in rows
            for _text, styles in spans
        ))

    def test_tui_code_blocks_use_normal_text_style(self):
        from types import SimpleNamespace

        fake_curses = SimpleNamespace(
            A_NORMAL=0,
            A_BOLD=1,
            A_DIM=2,
            A_UNDERLINE=4,
            A_REVERSE=8,
            has_colors=lambda: False,
        )
        attr = terminal_agent._markdown_curses_attr(fake_curses, {"code_block"})
        self.assertEqual(attr, fake_curses.A_NORMAL)

    def test_tui_transcript_paging_clamps_and_returns_to_follow_mode(self):
        self.assertEqual(
            terminal_agent._scroll_transcript(None, 30, 10, -1), 11
        )
        self.assertEqual(
            terminal_agent._scroll_transcript(1, 30, 10, -1), 0
        )
        self.assertEqual(
            terminal_agent._scroll_transcript(0, 30, 10, 1), 9
        )
        self.assertIsNone(
            terminal_agent._scroll_transcript(20, 30, 10, 1)
        )
        self.assertIsNone(
            terminal_agent._scroll_transcript(None, 5, 10, -1)
        )

    def test_plain_output_puts_two_blank_lines_between_text_and_tools(self):
        output = []

        def fake_print(*args, end="\n", flush=False):
            output.append("".join(str(arg) for arg in args) + end)

        with (
            patch("builtins.print", side_effect=fake_print),
            patch.object(terminal_agent.time, "sleep"),
            patch.object(terminal_agent, "_color_enabled", return_value=False),
        ):
            self.agent.emit("assistant", "Let me check the project.\n\n")
            self.agent.emit("tool", "Reviewing project /home/me")
            self.agent.emit("tool", "Exploring /home/me")
        self.assertEqual(
            "".join(output),
            "Let me check the project.\n\n\n› Reviewing project /home/me\n› Exploring /home/me\n",
        )

    def test_reply_that_announces_a_step_is_continued(self):
        tool_call = {"type": "function", "function": {"name": "list_directory", "arguments": {"path": "."}}}
        responses = [
            {"message": {"content": "I'll create a calculator. Let me first check the project directory.", "tool_calls": []}},
            {"message": {"content": "", "tool_calls": [tool_call]}},
            {"message": {"content": "Created calc.py.", "tool_calls": []}},
        ]

        def fake_request(*args, **kwargs):
            return responses.pop(0)

        with (
            patch.object(terminal_agent, "_request", side_effect=fake_request),
            patch.object(terminal_agent, "_tool", return_value="calc.py") as run_tool,
        ):
            self.agent.ask("Create a simple calculator app in Python")

        run_tool.assert_called_once()
        self.assertFalse(responses)
        self.assertEqual(self.agent.messages[-1]["content"], "Created calc.py.")
        nudges = [m for m in self.agent.messages if m["role"] == "user" and m["content"].startswith("Continue.")]
        self.assertEqual(len(nudges), 1)

    def test_reply_cut_off_by_token_limit_is_continued(self):
        responses = [
            {"message": {"content": "Here is the first half", "tool_calls": []}, "done_reason": "length"},
            {"message": {"content": " and the second half.", "tool_calls": []}, "done_reason": "stop"},
        ]
        with patch.object(terminal_agent, "_request", side_effect=lambda *a, **k: responses.pop(0)):
            self.agent.ask("Explain the project code")
        self.assertFalse(responses)
        self.assertEqual(self.agent.messages[-1]["content"], " and the second half.")

    def test_finished_replies_and_questions_are_not_continued(self):
        for content in (
            "Done. Let me know if you want any changes.",
            "Should I use Tkinter or a command-line interface?",
            "I created calc.py and ran it successfully.",
        ):
            with self.subTest(content=content):
                calls = []

                def fake_request(*args, **kwargs):
                    calls.append(1)
                    return {"message": {"content": content, "tool_calls": []}}

                with patch.object(terminal_agent, "_request", side_effect=fake_request):
                    self.agent.ask("Create a simple calculator app in Python")
                self.assertEqual(len(calls), 1)

    def test_continuation_nudges_are_bounded(self):
        calls = []

        def fake_request(*args, **kwargs):
            calls.append(1)
            return {"message": {"content": "Let me check the files.", "tool_calls": []}}

        with patch.object(terminal_agent, "_request", side_effect=fake_request):
            self.agent.ask("Fix the bug in this project")
        self.assertEqual(len(calls), 1 + terminal_agent.MAX_CONTINUE_NUDGES)

    def test_tool_markup_after_prose_is_parsed(self):
        content = (
            "Let me check the project first.\n"
            '<function name="list_directory"><param name="path">.</param></function>'
        )
        calls = terminal_agent._legacy_function_calls(content, None)
        self.assertEqual(calls[0]["function"], {"name": "list_directory", "arguments": {"path": "."}})

        qwen = 'Let me look.\n<tool_call>\n{"name": "read_file", "arguments": {"path": "a.py"}}\n</tool_call>'
        calls = terminal_agent._legacy_function_calls(qwen, None)
        self.assertEqual(calls[0]["function"], {"name": "read_file", "arguments": {"path": "a.py"}})

        self.assertEqual(terminal_agent._legacy_function_calls("No tools needed.", None), [])

    def test_request_keeps_prose_before_tool_markup(self):
        events = [
            {"message": {"content": "Let me check the project first.\n"}},
            {"message": {"content": '<tool_call>{"name": "list_directory", "arguments": {"path": "."}}</tool_call>'}},
            {"done": True, "done_reason": "stop"},
        ]

        class FakeResponse:
            def __iter__(self):
                for event in events:
                    yield (json.dumps(event) + "\n").encode("utf-8")

            def close(self):
                pass

        deltas = []
        with patch.object(terminal_agent.urlrequest, "urlopen", return_value=FakeResponse()):
            response = terminal_agent._request(
                "http://localhost:11434", "test", [{"role": "user", "content": "hi"}],
                lambda kind, text: deltas.append((kind, text)),
            )
        self.assertEqual(response["message"]["content"], "Let me check the project first.")
        self.assertEqual(response["message"]["tool_calls"][0]["function"]["name"], "list_directory")
        self.assertEqual(response["done_reason"], "stop")
        shown = "".join(text for kind, text in deltas if kind == "assistant")
        self.assertNotIn("tool_call", shown)

    def test_multi_step_prompts_keep_the_tools_for_later_steps(self):
        def names(prompt):
            return {tool["function"]["name"] for tool in terminal_agent._tools_for_prompt(prompt)}

        self.assertEqual(names("Read the file main.py"), {"read_file"})
        broad = names("Read the file main.py and fix the bug")
        self.assertTrue({"read_file", "edit_file", "write_file"} <= broad)
        self.assertIn("git_commit", names("Fix the bug and then commit the changes"))

    def test_empty_reply_is_continued_with_the_broad_tool_set(self):
        tool_call = {"type": "function", "function": {"name": "edit_file", "arguments": {"path": "main.py"}}}
        responses = [
            {"message": {"content": "", "tool_calls": []}},
            {"message": {"content": "", "tool_calls": [tool_call]}},
            {"message": {"content": "Fixed it.", "tool_calls": []}},
        ]
        tools_sent = []

        def fake_request(*args, **kwargs):
            tools_sent.append({tool["function"]["name"] for tool in kwargs.get("tools") or []})
            return responses.pop(0)

        with (
            patch.object(terminal_agent, "_request", side_effect=fake_request),
            patch.object(terminal_agent, "_tool", return_value="ok"),
        ):
            self.agent.ask("Read the file main.py")
        self.assertEqual(tools_sent[0], {"read_file"})
        self.assertIn("edit_file", tools_sent[1])
        self.assertEqual(self.agent.messages[-1]["content"], "Fixed it.")

    def test_long_conversations_are_fitted_without_losing_the_request(self):
        messages = [{"role": "system", "content": "system"}]
        messages.append({"role": "user", "content": "Build the calculator app"})
        for index in range(12):
            messages.append({"role": "assistant", "content": "", "tool_calls": [
                {"type": "function", "function": {"name": "read_file", "arguments": {"path": f"f{index}.py"}}}
            ]})
            messages.append({"role": "tool", "tool_name": "read_file", "content": f"{index}" * 6000})
        with patch.object(terminal_agent, "_num_ctx", return_value=8192):
            fitted, trimmed = terminal_agent._fit_messages(messages, [])
            budget = terminal_agent._context_budget_chars([])
        self.assertTrue(trimmed)
        self.assertEqual(fitted[0]["content"], "system")
        self.assertEqual(fitted[1]["content"], "Build the calculator app")
        self.assertEqual(fitted[-1]["content"], "11" * 6000)
        self.assertIn(terminal_agent.DROPPED_TOOL_OUTPUT, [m["content"] for m in fitted])
        self.assertLessEqual(sum(terminal_agent._message_chars(m) for m in fitted), budget)
        # The stored history is left untouched.
        self.assertEqual(messages[3]["content"], "0" * 6000)

        short = [{"role": "system", "content": "s"}, {"role": "user", "content": "hi"}]
        self.assertEqual(terminal_agent._fit_messages(short, [])[1], False)

    def test_large_tool_results_are_shortened_to_fit_the_context(self):
        responses = [
            {"message": {"content": "", "tool_calls": [
                {"type": "function", "function": {"name": "read_file", "arguments": {"path": "big.py"}}}
            ]}},
            {"message": {"content": "Read it.", "tool_calls": []}},
        ]
        with (
            patch.object(terminal_agent, "_num_ctx", return_value=8192),
            patch.object(terminal_agent, "_request", side_effect=lambda *a, **k: responses.pop(0)),
            patch.object(terminal_agent, "_tool", return_value="x" * 100_000),
        ):
            self.agent.ask("Read the file big.py")
        tool_message = next(m for m in self.agent.messages if m["role"] == "tool")
        self.assertLess(len(tool_message["content"]), 20_000)
        self.assertIn("shortened", tool_message["content"])

    def test_request_timeout_is_long_and_configurable(self):
        with patch.dict(os.environ, {"ULTRON_REQUEST_TIMEOUT": ""}):
            self.assertGreaterEqual(terminal_agent._request_timeout(), 600)
        with patch.dict(os.environ, {"ULTRON_REQUEST_TIMEOUT": "1200"}):
            self.assertEqual(terminal_agent._request_timeout(), 1200)

    def test_request_merges_streamed_tool_calls(self):
        events = [
            {"message": {"content": "Let me check. "}},
            {"message": {"content": "", "tool_calls": [
                {"index": 0, "function": {"name": "read_file", "arguments": ""}}
            ]}},
            {"message": {"tool_calls": [
                {"index": 0, "function": {"arguments": "{\"path\": "}}
            ]}},
            {"message": {"tool_calls": [
                {"index": 0, "function": {"arguments": "\"a.txt\"}"}}
            ]}},
            {"done": True},
        ]

        class FakeResponse:
            def __iter__(self):
                for event in events:
                    yield (json.dumps(event) + "\n").encode("utf-8")

            def close(self):
                pass

        deltas = []
        with patch.object(terminal_agent.urlrequest, "urlopen", return_value=FakeResponse()):
            response = terminal_agent._request(
                "http://localhost:11434", "test", [{"role": "user", "content": "hi"}],
                lambda kind, text: deltas.append((kind, text)),
            )
        message = response["message"]
        self.assertEqual(message["content"], "Let me check. ")
        self.assertEqual(len(message["tool_calls"]), 1)
        call = message["tool_calls"][0]
        self.assertEqual(call["function"]["name"], "read_file")
        self.assertEqual(call["function"]["arguments"], {"path": "a.txt"})


if __name__ == "__main__":
    unittest.main()
