"""Shared light tool router tests for the web app and terminal agent."""

import io
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ultron import create_app, terminal_agent
from ultron.blueprints import chat as chat_blueprint
from ultron.constants import DEFAULT_SETTINGS, TOOL_ROUTER_MODEL, TOOL_ROUTER_MODEL_ID
from ultron.services import ai_models, ollama, tool_router
from ultron.services.tool_router import RoutePlan, ToolRegistry, ToolSpec, execute_plan
from ultron.terminal_tools import TOOL_NAMES


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def read(self):
        return json.dumps(self.payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class ModelConfigurationTests(unittest.TestCase):
    def setUp(self):
        tool_router.reset_state()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(tool_router.reset_state)
        self.installed = ["qwen3.5:2b", "qwen3.5:0.8b"]
        self.patches = [
            mock.patch.object(ollama, "list_models", lambda *a, **k: list(self.installed)),
            mock.patch.object(ollama, "model_capabilities", lambda *a, **k: {"completion"}),
            mock.patch.object(ollama, "unload_model", mock.Mock(return_value=True)),
        ]
        for patch in self.patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.app = create_app({
            "TESTING": True, "TOOL_ROUTER": True,
            "DATABASE": os.path.join(self.tmp.name, "router.db"),
        })
        self.client = self.app.test_client()

    def test_router_model_is_the_official_lowercase_name(self):
        self.assertEqual(TOOL_ROUTER_MODEL_ID, "qwen3.5:0.8b")
        self.assertEqual(TOOL_ROUTER_MODEL["id"], "qwen3.5:0.8b")
        self.assertEqual(ai_models.router_model({}), "qwen3.5:0.8b")
        self.assertEqual(ai_models.router_status([])["id"], "qwen3.5:0.8b")
        self.assertTrue(ai_models.router_status(["qwen3.5:0.8b"])["installed"])
        self.assertFalse(ai_models.router_status([])["installed"])

    def test_settings_page_and_status_show_router_model(self):
        page = self.client.get("/settings").get_data(as_text=True)
        self.assertIn('data-router-model="qwen3.5:0.8b"', page)
        self.assertIn("Tool router", page)
        status = self.client.get("/api/ollama/status").get_json()
        self.assertEqual(status["router"]["id"], "qwen3.5:0.8b")
        self.assertTrue(status["router"]["installed"])

    def test_router_can_be_installed_and_removed_explicitly(self):
        with mock.patch.object(ollama, "pull_model", lambda url, model: iter([{"status": "success"}])):
            response = self.client.post("/api/ollama/pull", json={"model": "qwen3.5:0.8b"})
        self.assertEqual(response.status_code, 200)
        self.installed = ["qwen3.5:2b"]
        with mock.patch.object(ollama, "delete_model") as delete:
            response = self.client.post("/api/ollama/remove", json={"model": "qwen3.5:0.8b"})
        self.assertEqual(response.status_code, 200)
        delete.assert_called_once()
        # Nothing downloads on page load or settings save.
        with mock.patch.object(ollama, "pull_model") as pull:
            self.client.get("/settings")
            self.client.post("/settings", data={"operator_name": "Op"})
        pull.assert_not_called()


class RoutingGateTests(unittest.TestCase):
    def test_ordinary_conversation_and_general_questions_skip_routing(self):
        for text in (
            "Hello there", "Thanks!", "How are you?", "What is 2 + 2?",
            "Explain recursion.", "Who was Ada Lovelace?",
            "Write a poem about cats.", "Tell me a joke.",
        ):
            with self.subTest(text=text):
                self.assertFalse(tool_router.needs_routing(text, environment="web"))
                self.assertFalse(tool_router.needs_routing(text, environment="agent"))

    def test_tool_requests_route_in_both_environments(self):
        for text in (
            "What's on my calendar tomorrow?",
            "Create a note called Shopping.",
            "Search the web for recent Linux news.",
        ):
            with self.subTest(text=text):
                self.assertTrue(tool_router.needs_routing(text, environment="web"))
        for text in (
            "Read a.py", "Fix the bug in this project",
            "Show the Git status of this directory.",
            "Please frobnicate the widgets.",
        ):
            with self.subTest(text=text):
                self.assertTrue(tool_router.needs_routing(text, environment="agent"))

    def test_unfamiliar_wording_is_not_skipped_when_it_is_a_request(self):
        self.assertTrue(tool_router.needs_routing(
            "Please frobnicate the widgets.", environment="web"
        ))
        self.assertTrue(tool_router.needs_routing(
            "Do the thing we discussed.", environment="web", has_context=True
        ))
        self.assertFalse(tool_router.needs_routing(
            "Do the thing we discussed.", environment="web", has_context=False
        ))


class RegistryTests(unittest.TestCase):
    def test_web_registry_has_only_web_tools_and_filters_disabled_search(self):
        settings = dict(DEFAULT_SETTINGS)
        registry = chat_blueprint._web_tool_registry(settings)
        self.assertEqual(set(registry.names()), set(chat_blueprint.CHAT_TOOLS))
        self.assertNotIn("read_file", registry.names())
        self.assertNotIn("run_command", registry.names())
        settings["web_search_enabled"] = "0"
        disabled = chat_blueprint._web_tool_registry(settings)
        self.assertNotIn("web_search", disabled.names())
        self.assertNotIn("fetch_webpage", disabled.names())
        self.assertIn("create_note", disabled.names())

    def test_agent_registry_has_only_agent_tools(self):
        registry = terminal_agent._agent_registry()
        self.assertEqual(set(registry.names()), set(TOOL_NAMES))
        self.assertIn("read_file", registry.names())
        self.assertNotIn("create_note", registry.names())


class ValidationTests(unittest.TestCase):
    def setUp(self):
        tool_router.reset_state()
        self.addCleanup(tool_router.reset_state)
        self.registry = ToolRegistry("web", [
            ToolSpec("read_item", "Read", (("id", "integer"),), ("id",), read_only=True),
            ToolSpec("create_item", "Create", (("title", "string"), ("count", "integer")), ("title",), mutating=True),
        ])

    def _route(self, payloads):
        calls = []

        def fake_complete(base_url, messages, timeout):
            index = min(len(calls), len(payloads) - 1)
            calls.append(messages)
            value = payloads[index]
            if isinstance(value, Exception):
                raise value
            return value

        with mock.patch.object(tool_router, "_complete_router", side_effect=fake_complete):
            plan = tool_router.route("http://x", "Create an item", self.registry, use_cache=False)
        return plan, calls

    def test_valid_plan_with_dependency_and_compact_request(self):
        plan, calls = self._route([
            json.dumps({"tools": [
                {"name": "read_item", "arguments": {"id": 1}},
                {"name": "create_item", "arguments": {"title": "X"}, "depends_on": [0]},
            ]})
        ])
        self.assertEqual(plan.status, "plan")
        self.assertEqual([call["name"] for call in plan.calls], ["read_item", "create_item"])
        self.assertEqual(plan.calls[1]["depends_on"], (0,))
        self.assertEqual(len(calls), 1)
        self.assertIn("read_item", calls[0][0]["content"])

    def test_invalid_json_gets_one_controlled_recovery_attempt(self):
        plan, calls = self._route([
            "not json", json.dumps({"tools": [{"name": "read_item", "arguments": {"id": 3}}]}),
        ])
        self.assertEqual(plan.status, "plan")
        self.assertEqual(len(calls), 2)
        self.assertEqual(plan.calls[0]["name"], "read_item")
        self.assertEqual(tool_router.metrics()["invalid_json"], 1)

    def test_invalid_json_twice_returns_fallback(self):
        plan, calls = self._route(["not json", "still not json"])
        self.assertEqual(plan.status, "fallback")
        self.assertEqual(len(calls), 2)

    def test_unavailable_or_wrong_environment_tool_is_rejected(self):
        plan, _ = self._route([json.dumps({"tools": [{"name": "read_file", "arguments": {"path": "a.py"}}]})])
        self.assertEqual(plan.status, "fallback")
        self.assertIn("not available", plan.reason)

    def test_missing_required_argument_asks_a_clarification(self):
        plan, _ = self._route([json.dumps({"tools": [{"name": "create_item", "arguments": {}}]})])
        self.assertEqual(plan.status, "clarify")
        self.assertIn("title", plan.clarify)
        self.assertEqual(plan.calls, ())

    def test_unknown_argument_or_wrong_type_is_rejected(self):
        for payload in (
            {"tools": [{"name": "read_item", "arguments": {"id": 1, "extra": 2}}]},
            {"tools": [{"name": "read_item", "arguments": {"id": "one"}}]},
            {"tools": [{"name": "read_item", "arguments": {"id": 1}, "depends_on": [0]}]},
        ):
            with self.subTest(payload=payload):
                plan, _ = self._route([json.dumps(payload)])
                self.assertEqual(plan.status, "fallback")

    def test_timeout_returns_fallback(self):
        plan, calls = self._route([ollama.OllamaError("Could not reach the tool router.")])
        self.assertEqual(plan.status, "fallback")
        self.assertEqual(len(calls), 1)

    def test_explicit_clarification_runs_nothing(self):
        plan, _ = self._route([json.dumps({"tools": [], "clarify": "Which item do you mean?"})])
        self.assertEqual(plan.status, "clarify")
        self.assertEqual(plan.clarify, "Which item do you mean?")

    def test_repeated_unchanged_request_uses_cache(self):
        payload = json.dumps({"tools": [{"name": "read_item", "arguments": {"id": 1}}]})
        with mock.patch.object(tool_router, "_complete_router", return_value=payload) as complete:
            first = tool_router.route("http://x", "Read item 1", self.registry, today="2027-01-01 10:00")
            second = tool_router.route("http://x", "Read item 1", self.registry, today="2027-01-01 10:01")
        self.assertEqual(first.status, "plan")
        self.assertTrue(second.cached)
        self.assertEqual(complete.call_count, 1)

    def test_model_request_is_compact_and_uses_router_model_config(self):
        payload = json.dumps({"tools": []})
        captured = {}

        def fake_urlopen(request, timeout=None):
            captured.update(json.loads(request.data))
            return FakeResponse({"message": {"content": payload}})

        with mock.patch.object(tool_router.urlrequest, "urlopen", fake_urlopen):
            plan = tool_router.route("http://x", "Hello", self.registry, use_cache=False)
        self.assertEqual(plan.status, "none")
        self.assertEqual(captured["model"], "qwen3.5:0.8b")
        self.assertEqual(captured["format"]["type"], "object")
        self.assertIn("read_item", captured["format"]["properties"]["tools"]["items"]["properties"]["name"]["enum"])
        self.assertFalse(captured["stream"])
        self.assertEqual(captured["keep_alive"], tool_router.ROUTER_KEEP_ALIVE)
        self.assertLessEqual(captured["options"]["num_ctx"], 2048)
        self.assertLessEqual(captured["options"]["num_predict"], 256)
        self.assertEqual(captured["options"]["temperature"], 0)
        self.assertIs(captured["think"], False)
        self.assertLess(len(json.dumps(captured["messages"])), 6000)


class ExecutionTests(unittest.TestCase):
    def setUp(self):
        tool_router.reset_state()
        self.addCleanup(tool_router.reset_state)
        self.registry = ToolRegistry("web", [
            ToolSpec("read_item", "Read", (("id", "integer"),), ("id",), read_only=True),
            ToolSpec("create_item", "Create", (("title", "string"),), ("title",), mutating=True),
        ])

    def _plan(self, *calls):
        return RoutePlan("plan", calls=tuple(calls))

    def test_dependent_call_is_skipped_when_parent_fails(self):
        plan = self._plan(
            {"name": "create_item", "arguments": {"title": "A"}, "depends_on": ()},
            {"name": "create_item", "arguments": {"title": "B"}, "depends_on": (0,)},
        )
        calls = []

        def executor(name, args):
            calls.append(args["title"])
            if args["title"] == "A":
                raise RuntimeError("disk full")
            return {"ok": True}

        results = tool_router.execute_plan(self.registry, plan, executor)
        self.assertEqual(calls, ["A"])
        self.assertFalse(results[0]["success"])
        self.assertFalse(results[1]["success"])
        self.assertTrue(results[1]["skipped"])
        self.assertEqual(tool_router.metrics()["failed_executions"], 1)

    def test_read_only_tool_retries_once_but_mutation_does_not(self):
        read_plan = self._plan({"name": "read_item", "arguments": {"id": 1}, "depends_on": ()})
        attempts = []

        def flaky(name, args):
            attempts.append(name)
            if len(attempts) == 1:
                raise TimeoutError("slow")
            return {"item": "ok"}

        results = tool_router.execute_plan(self.registry, read_plan, flaky)
        self.assertEqual(len(attempts), 2)
        self.assertTrue(results[0]["success"])

        mutation_plan = self._plan({"name": "create_item", "arguments": {"title": "X"}, "depends_on": ()})
        attempts.clear()

        def fail(name, args):
            attempts.append(name)
            raise RuntimeError("no")

        results = tool_router.execute_plan(self.registry, mutation_plan, fail)
        self.assertEqual(len(attempts), 1)
        self.assertFalse(results[0]["success"])

    def test_duplicate_mutation_is_not_executed_twice(self):
        plan = self._plan({"name": "create_item", "arguments": {"title": "Same"}, "depends_on": ()})
        runs = []

        def executor(name, args):
            runs.append(args["title"])
            return {"item": {"title": args["title"]}}

        first = tool_router.execute_plan(self.registry, plan, executor)
        second = tool_router.execute_plan(self.registry, plan, executor)
        self.assertEqual(runs, ["Same"])
        self.assertTrue(first[0]["success"])
        self.assertTrue(second[0]["duplicate"])
        self.assertEqual(tool_router.metrics()["duplicate_mutations_blocked"], 1)

    def test_explicit_failure_is_reported_as_failure(self):
        tool_router.reset_state()
        plan = self._plan({"name": "create_item", "arguments": {"title": "Bad"}, "depends_on": ()})
        results = tool_router.execute_plan(
            self.registry, plan, lambda name, args: {"error": "not saved"}
        )
        self.assertFalse(results[0]["success"])
        self.assertEqual(results[0]["result"], {"error": "not saved"})

    def test_approval_needed_unknown_outcomes_and_nonzero_commands_are_not_success(self):
        for result in (
            {"requires_user_approval": True},
            {"outcome_unknown": True},
            {"exit_code": 2, "output": "command failed"},
            {"ok": False},
            {"success": False},
        ):
            with self.subTest(result=result):
                self.assertFalse(tool_router.tool_result_succeeded(result))
        self.assertTrue(tool_router.tool_result_succeeded({"document": {"id": 4}}))
        self.assertTrue(tool_router.tool_result_succeeded({"ok": True, "error": None, "results": []}))

    def test_successful_result_with_null_error_is_successful(self):
        plan = self._plan({"name": "read_item", "arguments": {"id": 3}, "depends_on": ()})
        results = tool_router.execute_plan(
            self.registry, plan,
            lambda _name, _args: {"ok": True, "error": None, "results": []},
        )
        self.assertTrue(results[0]["success"])

    def test_independent_read_only_calls_run_in_parallel(self):
        import threading
        read_registry = ToolRegistry("web", [
            ToolSpec("read_a", "Read A", (("id", "integer"),), ("id",), read_only=True),
            ToolSpec("read_b", "Read B", (("id", "integer"),), ("id",), read_only=True),
        ])
        plan = self._plan(
            {"name": "read_a", "arguments": {"id": 1}, "depends_on": ()},
            {"name": "read_b", "arguments": {"id": 2}, "depends_on": ()},
        )
        barrier = threading.Barrier(2)

        def executor(name, args):
            # Both workers must overlap; a sequential run would time out here.
            barrier.wait(timeout=1)
            return {"tool": name}

        results = execute_plan(read_registry, plan, executor)
        self.assertEqual([result["name"] for result in results], ["read_a", "read_b"])
        self.assertTrue(all(result["success"] for result in results))


class WebIntegrationTests(unittest.TestCase):
    def setUp(self):
        tool_router.reset_state()
        self.addCleanup(tool_router.reset_state)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.installed = ["qwen3.5:2b", "qwen3.5:0.8b"]
        self.patches = [
            mock.patch.object(ollama, "list_models", lambda *a, **k: list(self.installed)),
            mock.patch.object(ollama, "model_capabilities", lambda *a, **k: {"completion"}),
            mock.patch.object(ollama, "unload_model", mock.Mock(return_value=True)),
        ]
        for patch in self.patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.app = create_app({
            "TESTING": True, "TOOL_ROUTER": True,
            "DATABASE": os.path.join(self.tmp.name, "web-router.db"),
        })
        self.client = self.app.test_client()

    def _conversation(self, message):
        return self.client.post(
            "/api/conversations", json={"first_message": message}
        ).get_json()

    def test_ordinary_chat_skips_the_router_completely(self):
        conversation = self._conversation("Hello there")
        seen = {}

        def fake_stream(**kwargs):
            seen.update(kwargs)
            yield "Hi there."

        with (
            mock.patch.object(chat_blueprint.ollama, "stream_chat", fake_stream),
            mock.patch.object(tool_router, "available", side_effect=AssertionError("router should be skipped")),
            mock.patch.object(tool_router, "route", side_effect=AssertionError("router should be skipped")),
        ):
            response = self.client.post(
                f"/api/conversations/{conversation['id']}/stream", json={}, buffered=True
            )
        self.assertEqual(response.status_code, 200)
        self.assertIn("Hi there.", response.get_data(as_text=True))
        self.assertEqual(seen["model"], "qwen3.5:2b")

    def test_router_executes_mutation_and_returns_verified_summary_without_extra_model_call(self):
        conversation = self._conversation("Create a note called Shopping with content buy milk")
        plan = RoutePlan("plan", calls=(
            {"name": "create_note", "arguments": {"title": "Shopping", "content": "buy milk"}, "depends_on": ()},
        ))
        with (
            mock.patch.object(tool_router, "available", return_value=True),
            mock.patch.object(tool_router, "route", return_value=plan) as route,
            mock.patch.object(chat_blueprint.ollama, "stream_chat", side_effect=AssertionError("main model should not run")),
        ):
            response = self.client.post(
                f"/api/conversations/{conversation['id']}/stream", json={}, buffered=True
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(route.call_count, 1)
        notes = self.client.get("/api/notes").get_json()["notes"]
        self.assertEqual([note["title"] for note in notes], ["Shopping"])
        self.assertEqual(notes[0]["content"], "buy milk")
        body = response.get_data(as_text=True)
        self.assertIn("Created “Shopping”", body)

    def test_router_deletes_calendar_event_by_title(self):
        event = self.client.post("/api/events", json={
            "title": "Meeting", "date": "2027-02-10", "start_time": "09:00",
        }).get_json()["event"]
        conversation = self._conversation("Delete 'Meeting' from the calendar")
        plan = RoutePlan("plan", calls=(
            {"name": "delete_calendar_event", "arguments": {"title": "Meeting"}, "depends_on": ()},
        ))
        with (
            mock.patch.object(tool_router, "available", return_value=True),
            mock.patch.object(tool_router, "route", return_value=plan),
            mock.patch.object(chat_blueprint.ollama, "stream_chat", side_effect=AssertionError("main model should not run")),
        ):
            response = self.client.post(
                f"/api/conversations/{conversation['id']}/stream", json={}, buffered=True
            )
        self.assertEqual(response.status_code, 200)
        events = self.client.get("/api/events").get_json()["events"]
        self.assertNotIn(event["id"], [item["id"] for item in events])
        self.assertIn("Deleted “Meeting” from your calendar.", response.get_data(as_text=True))

    def test_router_read_result_is_passed_to_main_model(self):
        conversation = self._conversation("Read my notes about Shopping")
        plan = RoutePlan("plan", calls=(
            {"name": "read_notes", "arguments": {"query": "Shopping"}, "depends_on": ()},
        ))
        model_calls = []

        def fake_stream(**kwargs):
            model_calls.append(kwargs["messages"])
            yield "You have no notes about Shopping."

        with (
            mock.patch.object(tool_router, "available", return_value=True),
            mock.patch.object(tool_router, "route", return_value=plan),
            mock.patch.object(chat_blueprint.ollama, "stream_chat", fake_stream),
        ):
            response = self.client.post(
                f"/api/conversations/{conversation['id']}/stream", json={}, buffered=True
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(model_calls), 1)
        system_text = model_calls[0][0]["content"]
        self.assertIn("verified backend results", system_text)
        self.assertIn("read_notes", system_text)
        self.assertIn("You have no notes about Shopping.", response.get_data(as_text=True))

    def test_router_clarification_is_returned_without_running_tools_or_main_model(self):
        conversation = self._conversation("Create a note")
        plan = RoutePlan("clarify", clarify="What should the note say?")
        with (
            mock.patch.object(tool_router, "available", return_value=True),
            mock.patch.object(tool_router, "route", return_value=plan),
            mock.patch.object(chat_blueprint.ollama, "stream_chat", side_effect=AssertionError("main model should not run")),
        ):
            response = self.client.post(
                f"/api/conversations/{conversation['id']}/stream", json={}, buffered=True
            )
        self.assertEqual(response.status_code, 200)
        self.assertIn("What should the note say?", response.get_data(as_text=True))
        self.assertEqual(self.client.get("/api/notes").get_json()["notes"], [])

    def test_router_fallback_keeps_existing_main_model_tool_path(self):
        conversation = self._conversation("Create a note called Fallback with content hello")
        calls = []

        def fake_stream(**kwargs):
            calls.append(kwargs["messages"])
            if len(calls) == 1:
                yield json.dumps({
                    "ultron_tool": "create_note",
                    "arguments": {"title": "Fallback", "content": "hello"},
                })
            else:
                yield "Saved the Fallback note."

        with (
            mock.patch.object(tool_router, "available", return_value=True),
            mock.patch.object(tool_router, "route", return_value=RoutePlan("fallback", reason="timeout")),
            mock.patch.object(chat_blueprint.ollama, "stream_chat", fake_stream),
        ):
            response = self.client.post(
                f"/api/conversations/{conversation['id']}/stream", json={}, buffered=True
            )
        self.assertEqual(response.status_code, 200)
        notes = self.client.get("/api/notes").get_json()["notes"]
        self.assertEqual([note["title"] for note in notes], ["Fallback"])

    def test_web_registry_refuses_tools_outside_the_web_environment(self):
        settings = dict(DEFAULT_SETTINGS)
        registry = chat_blueprint._web_tool_registry(settings)
        self.assertIsNone(registry.get("read_file"))
        plan = RoutePlan("plan", calls=(
            {"name": "run_command", "arguments": {"command": "rm -rf /"}, "depends_on": ()},
        ))
        with (
            mock.patch.object(tool_router, "available", return_value=True),
            mock.patch.object(tool_router, "route", return_value=plan),
            mock.patch.object(chat_blueprint.ollama, "stream_chat", side_effect=AssertionError("main model should run fallback")),
        ):
            # The executor still validates the registry, so an unavailable tool
            # is skipped and never runs.
            results = tool_router.execute_plan(registry, plan, lambda n, a: {"ok": True})
        self.assertTrue(results[0]["skipped"])
        self.assertFalse(results[0]["success"])


class AgentIntegrationTests(unittest.TestCase):
    def setUp(self):
        tool_router.reset_state()
        self.addCleanup(tool_router.reset_state)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.old_cwd = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(lambda: os.chdir(self.old_cwd))

    def _agent(self):
        with mock.patch.object(terminal_agent, "_supports_thinking", return_value=False):
            return terminal_agent.TerminalAgent(
                "http://localhost:11434", "qwen3.5:2b", use_router=True
            )

    def test_agent_router_executes_tool_and_main_model_answers(self):
        agent = self._agent()
        plan = RoutePlan("plan", calls=(
            {"name": "read_file", "arguments": {"path": "sample.py"}, "depends_on": ()},
        ))
        requests = []

        def fake_request(*args, **kwargs):
            requests.append(kwargs.get("messages") if "messages" in kwargs else args[2])
            return {"message": {"content": "It adds two numbers.", "tool_calls": []}}

        with (
            mock.patch.object(terminal_agent, "_installed_models", return_value=["qwen3.5:0.8b", "qwen3.5:2b"]),
            mock.patch.object(tool_router, "route", return_value=plan) as route,
            mock.patch.object(terminal_agent, "_request", side_effect=fake_request),
            mock.patch.object(terminal_agent, "_tool", return_value="def add(a, b): return a + b") as run_tool,
            mock.patch("builtins.print"),
        ):
            agent.prepare_request()
            agent.ask("Inspect sample.py and tell me what it does.")
        self.assertEqual(route.call_count, 1)
        run_tool.assert_called_once()
        self.assertEqual(agent.last_metrics["tool_router_status"], "plan")
        self.assertEqual(agent.last_metrics["routed_tool_call_count"], 1)
        self.assertEqual(len(requests), 1)
        self.assertTrue(any(
            message.get("role") == "tool" and "def add" in message.get("content", "")
            for message in requests[0]
        ))
        self.assertEqual(agent.messages[-1]["content"], "It adds two numbers.")

    def test_agent_ordinary_conversation_skips_router(self):
        agent = self._agent()
        with (
            mock.patch.object(terminal_agent, "_installed_models", side_effect=AssertionError("router unavailable check should be skipped")),
            mock.patch.object(tool_router, "route", side_effect=AssertionError("router should be skipped")),
            mock.patch.object(terminal_agent, "_request", return_value={"message": {"content": "Hi.", "tool_calls": []}}),
            mock.patch("builtins.print"),
        ):
            agent.prepare_request()
            agent.ask("Hello there")
        self.assertEqual(agent.messages[-1]["content"], "Hi.")

    def test_agent_router_clarification_returns_without_main_model(self):
        agent = self._agent()
        events = []
        agent.on_event = lambda kind, text: events.append((kind, text))
        with (
            mock.patch.object(terminal_agent, "_installed_models", return_value=["qwen3.5:0.8b"]),
            mock.patch.object(tool_router, "route", return_value=RoutePlan("clarify", clarify="Which file?")),
            mock.patch.object(terminal_agent, "_request", side_effect=AssertionError("main model should not run")),
        ):
            agent.prepare_request()
            agent.ask("Read a.py")
        self.assertIn(("assistant", "Which file?"), events)
        self.assertEqual(agent.messages[-1]["content"], "Which file?")

    def test_agent_router_timeout_falls_back_to_native_tool_calling(self):
        agent = self._agent()
        responses = [
            {"message": {"content": "", "tool_calls": [{
                "type": "function",
                "function": {"name": "read_file", "arguments": {"path": "sample.py"}},
            }]}},
            {"message": {"content": "Done.", "tool_calls": []}},
        ]
        with (
            mock.patch.object(terminal_agent, "_installed_models", return_value=["qwen3.5:0.8b"]),
            mock.patch.object(tool_router, "route", return_value=RoutePlan("fallback", reason="timeout")),
            mock.patch.object(terminal_agent, "_request", side_effect=lambda *a, **k: responses.pop(0)),
            mock.patch.object(terminal_agent, "_tool", return_value="file text") as run_tool,
            mock.patch("builtins.print"),
        ):
            agent.prepare_request()
            agent.ask("Read sample.py")
        run_tool.assert_called_once()
        self.assertEqual(agent.messages[-1]["content"], "Done.")


if __name__ == "__main__":
    unittest.main()
