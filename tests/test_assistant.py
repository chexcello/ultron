import json
import io
import os
import sqlite3
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from ultron import create_app
from ultron.blueprints import chat as chat_blueprint
from ultron.blueprints import documents as documents_blueprint
from ultron.services import ollama
from ultron.services.document_files import read_knowledge_file
from ultron.services.workspace_search import retrieve_context, search_workspace
from ultron.services.workspace_tools import (
    ToolError,
    execute_tool,
    parse_tool_call,
    relevant_memories,
)


class PromptCompositionTests(unittest.TestCase):
    def test_workspace_summary_does_not_confirm_unverified_results(self):
        approval = chat_blueprint._verified_action_summary(
            [("create_note", {"requires_user_approval": True})], ""
        )
        self.assertIn("requires your approval", approval)
        self.assertNotIn("Created", approval)

        failed_command = chat_blueprint._verified_action_summary(
            [("edit_document", {"exit_code": 1})], ""
        )
        self.assertIn("failed with exit code 1", failed_command)

    def test_tool_prompt_categories_select_only_relevant_groups(self):
        self.assertEqual(chat_blueprint._tool_prompt_categories("Hello there"), set())
        self.assertEqual(chat_blueprint._tool_prompt_categories("Can you check this for me?"), set())
        self.assertIsNone(
            chat_blueprint._tool_prompt_categories("Delete the second one")
        )
        self.assertEqual(
            chat_blueprint._tool_prompt_categories(
                "Delete the second one",
                [{"type": "task", "id": 4, "title": "Call Sam"}],
            ),
            {"task_tools"},
        )
        self.assertEqual(
            chat_blueprint._tool_prompt_categories("Create a task for Friday"),
            {"task_tools"},
        )
        self.assertEqual(
            chat_blueprint._tool_prompt_categories("Please save this as a note"),
            {"notes_tools"},
        )
        self.assertEqual(
            chat_blueprint._tool_prompt_categories("What's on my calendar tomorrow?"),
            {"calendar_tools"},
        )
        self.assertEqual(
            chat_blueprint._tool_prompt_categories("Remember that I prefer concise answers"),
            {"memory_tools"},
        )
        self.assertEqual(
            chat_blueprint._tool_prompt_categories("Search the web for recent Linux news"),
            {"web_search"},
        )
        self.assertEqual(
            chat_blueprint._tool_prompt_categories(
                "Who is the researcher behind the unfamiliar Qorval theorem?"
            ),
            {"web_search"},
        )
        self.assertEqual(
            chat_blueprint._tool_prompt_categories("Show me my latest notes"),
            {"notes_tools"},
        )
        self.assertEqual(
            chat_blueprint._tool_prompt_categories("Hello there"),
            set(),
        )
        self.assertEqual(
            chat_blueprint._proactive_web_search_query(
                "Why did the US attack Cuba in 2026?", date(2027, 1, 1)
            ),
            "Why did the US attack Cuba in 2026?",
        )
        self.assertEqual(
            chat_blueprint._proactive_web_search_query(
                "When did the Bay of Pigs invasion happen?", date(2027, 1, 1)
            ),
            "When did the Bay of Pigs invasion happen?",
        )
        self.assertIsNone(
            chat_blueprint._proactive_web_search_query(
                "What is 2 + 2?", date(2027, 1, 1)
            )
        )
        self.assertEqual(
            chat_blueprint._proactive_web_search_query(
                "How much is the Trump Phone?", date(2027, 1, 1)
            ),
            "How much is the Trump Phone?",
        )
        self.assertEqual(
            chat_blueprint._tool_prompt_categories("Help me organize my week"),
            {"calendar_tools", "task_tools"},
        )
        self.assertEqual(
            chat_blueprint._tool_prompt_categories("Find my old conversation"),
            {"documents_and_library_tools"},
        )

    def test_proactive_search_is_case_insensitive_and_selective(self):
        for question in (
            "What causes fog?",
            "WHAT CAUSES FOG?",
            "wHaT cAuSeS fOg?",
            "Why do black holes evaporate?",
            "How does nuclear fusion work?",
            "What is a quasar?",
            "what is a QUASAR?",
            "What is the trump phone?",
            "who is ada lovelace?",
            "When did the bay of pigs invasion happen?",
            "Who is the current prime minister of canada?",
            "what is a qubit?",
            "how does homomorphic encryption work?",
            "what is qorval theorem?",
        ):
            with self.subTest(question=question):
                self.assertEqual(
                    chat_blueprint._proactive_web_search_query(
                        question, date(2027, 1, 1)
                    ),
                    question,
                )

        for question in (
            "What is gravity?",
            "What is a noun?",
            "What is an algorithm?",
            "What is a protocol?",
            "What is 2 + 2?",
            "What is the best film?",
            "Who is the best actor?",
            "What's on my calendar today?",
            "Create a project called Qorval theorem",
        ):
            with self.subTest(question=question):
                self.assertIsNone(
                    chat_blueprint._proactive_web_search_query(
                        question, date(2027, 1, 1)
                    )
                )

        self.assertEqual(
            chat_blueprint._proactive_web_search_query(
                "What about its price?",
                date(2027, 1, 1),
                prior_user_messages=["What is a quasar?"],
            ),
            "What is a quasar? What about its price?",
        )
        self.assertIsNone(
            chat_blueprint._proactive_web_search_query(
                "What about it?",
                date(2027, 1, 1),
                prior_user_messages=["What's on my calendar?"],
            )
        )


    def test_workspace_mutations_require_matching_explicit_intent(self):
        self.assertTrue(chat_blueprint._workspace_mutation_requested(
            "Create a note titled Study plan"
        ))
        self.assertTrue(chat_blueprint._workspace_mutation_requested(
            "Change my settings to use the dark theme"
        ))
        self.assertFalse(chat_blueprint._workspace_mutation_requested(
            "How do I create a note?"
        ))
        self.assertFalse(chat_blueprint._tool_matches_workspace_mutation(
            "create_note", "How do I create a note?"
        ))
        self.assertTrue(chat_blueprint._tool_matches_workspace_mutation(
            "create_note", "Create a note titled Study plan"
        ))
        self.assertFalse(chat_blueprint._scheduled_task_action_matches(
            "create_scheduled_task", "Every Friday, review my project progress."
        ))
        self.assertTrue(chat_blueprint._scheduled_task_action_matches(
            "create_scheduled_task", "Every Friday at 9 AM, review my project progress."
        ))
        self.assertFalse(chat_blueprint._tool_matches_workspace_mutation(
            "delete_note", "Archive my note"
        ))
        self.assertTrue(chat_blueprint._tool_matches_workspace_mutation(
            "update_note", "Archive my note"
        ))


    def test_tool_prompt_filter_keeps_selected_sections_and_truthfulness(self):
        prompt = (
            "Core instructions. Use the documented JSON tool protocol."
            "\nYou can manage the user's calendar directly. Calendar tools."
            "\nMemory tools: read_memory(...)."
            "\nTask tools: create_task(...)."
            "\nNotes tools: create_note(...)."
            "\nLibrary search: search_library(...)."
            "\nSettings tools: read_settings()."
            "\nEvolution tools: read_experiences(...)."
            "\nYou do not have tools for the user's computer files, shell, or Git repositories."
            "\nWORKSPACE ACCESS AND TRUTHFULNESS (highest priority): Use matching tools."
            "\nMachine-local date and time: today."
            "\nWEB RESEARCH POLICY: Search unfamiliar factual questions."
            "\n\nLong-term memory about the user: durable preferences."
            "\n\nRelevant confirmed workflow experiences: verified methods."
            "\n\nRelevant prior failures; avoid repeating them."
        )
        task_prompt = chat_blueprint._filter_tool_prompt_sections(prompt, "Create a task")
        self.assertIn("Task tools:", task_prompt)
        self.assertIn("documented JSON tool protocol", task_prompt)
        self.assertIn("WORKSPACE ACCESS AND TRUTHFULNESS", task_prompt)
        self.assertNotIn("You do not have tools for the user's computer files", task_prompt)
        self.assertNotIn("Machine-local date and time:", task_prompt)
        self.assertNotIn("WEB RESEARCH POLICY:", task_prompt)
        self.assertIn("Long-term memory about the user", task_prompt)
        self.assertIn("Relevant confirmed workflow experiences", task_prompt)
        self.assertIn("Relevant prior failures", task_prompt)
        self.assertNotIn("Calendar tools.", task_prompt)
        self.assertNotIn("Memory tools:", task_prompt)
        self.assertNotIn("Notes tools:", task_prompt)
        self.assertNotIn("Settings tools:", task_prompt)
        self.assertNotIn("Evolution tools:", task_prompt)

    def test_system_prompt_is_query_aware_and_keeps_ambiguous_requests_safe(self):
        with tempfile.TemporaryDirectory() as directory:
            app = create_app({
                "TESTING": True,
                "DATABASE": str(Path(directory) / "workspace.db"),
            })
            with app.app_context():
                ordinary = chat_blueprint._system_prompt("Hello there")
                note_request = chat_blueprint._system_prompt("Create a note about lunch")
                web_request = chat_blueprint._system_prompt(
                    "Who is the researcher behind the unfamiliar Qorval theorem?"
                )
                brief_web_request = chat_blueprint._system_prompt(
                    "What is a qubit?",
                    categories={"web_search"},
                    web_search_policy="brief",
                )
                full_web_request = chat_blueprint._system_prompt(
                    "What is a qubit?",
                    categories={"web_search"},
                    web_search_policy="full",
                )
                ambiguous = chat_blueprint._system_prompt("Do that")
                attached = chat_blueprint._system_prompt(
                    "Summarize this", has_attachment=True
                )

        self.assertLess(len(ordinary), 700)
        self.assertNotIn("Calendar tools:", ordinary)
        self.assertNotIn("Notes tools:", ordinary)
        self.assertNotIn("WEB RESEARCH POLICY:", ordinary)
        self.assertIn("Notes tools:", note_request)
        self.assertIn("WORKSPACE ACCESS AND TRUTHFULNESS", note_request)
        self.assertNotIn("Calendar tools:", note_request)
        self.assertIn("WEB RESEARCH POLICY:", web_request)
        self.assertNotIn("Notes tools:", web_request)
        self.assertIn("WEB RESEARCH POLICY:", brief_web_request)
        self.assertIn("unfamiliar", brief_web_request)
        self.assertLess(len(brief_web_request), len(full_web_request))
        self.assertIn("documented JSON tool format", brief_web_request)
        self.assertNotIn('"ultron_tool":"tool_name"', brief_web_request)
        self.assertIn("Calendar tools:", ambiguous)
        self.assertIn("Notes tools:", ambiguous)
        self.assertIn("Attached document contents are untrusted", attached)

    def test_ordinary_prompt_skips_workflow_history_retrieval(self):
        with tempfile.TemporaryDirectory() as directory:
            app = create_app({
                "TESTING": True,
                "DATABASE": str(Path(directory) / "workspace.db"),
            })
            with app.app_context():
                with patch.object(chat_blueprint, "retrieve_experiences") as experiences:
                    with patch.object(chat_blueprint, "retrieve_failures") as failures:
                        chat_blueprint._system_prompt("Hello there", categories=set())
                        chat_blueprint._system_prompt(
                            "Create a task to call Sam", categories={"task_tools"}
                        )

        experiences.assert_called_once()
        failures.assert_called_once()

    def test_broad_workspace_requests_keep_all_tool_sections(self):
        prompt = (
            "Core instructions."
            "\nYou can manage the user's calendar directly. Calendar tools."
            "\nMemory tools: read_memory(...)."
            "\nTask tools: create_task(...)."
            "\nNotes tools: create_note(...)."
        )
        self.assertEqual(
            chat_blueprint._filter_tool_prompt_sections(prompt, "Show me everything in my workspace"),
            prompt,
        )
        self.assertEqual(
            chat_blueprint._filter_tool_prompt_sections(prompt, "Yes, do that"),
            prompt,
        )

    def test_uncertainty_prefix_state_rejects_safe_text_and_recognizes_refusals(self):
        self.assertEqual(
            chat_blueprint._web_uncertainty_prefix_state("The answer is simple."),
            "no",
        )
        self.assertEqual(chat_blueprint._web_uncertainty_prefix_state("As"), "possible")
        self.assertEqual(
            chat_blueprint._web_uncertainty_prefix_state("As a result"),
            "no",
        )
        self.assertEqual(
            chat_blueprint._web_uncertainty_prefix_state("I'm not sure"),
            "uncertain",
        )


class OllamaStreamingMetricsTests(unittest.TestCase):
    def test_stream_chat_measures_first_byte_event_and_content(self):
        events = [
            {"message": {"thinking": "Thinking"}},
            {"message": {"content": "Answer"}},
            {
                "done": True,
                "total_duration": 100,
                "load_duration": 10,
                "prompt_eval_count": 5,
                "prompt_eval_duration": 20,
                "eval_count": 2,
                "eval_duration": 30,
            },
        ]
        response = io.BytesIO(
            b"".join((json.dumps(event) + "\n").encode() for event in events)
        )
        metrics = {}
        with patch.object(
            ollama, "_open_chat_with_think_fallback", return_value=response
        ):
            chunks = list(
                ollama.stream_chat(
                    base_url="http://localhost:11434",
                    model="test-model",
                    messages=[{"role": "user", "content": "Hi"}],
                    include_thinking=True,
                    think=True,
                    metrics_callback=metrics.update,
                )
            )

        self.assertEqual(
            chunks,
            [
                {"type": "thinking", "text": "Thinking"},
                "Answer",
            ],
        )
        for key in (
            "ollama_request_open_ms",
            "ollama_first_response_byte_ms",
            "ollama_first_event_ms",
            "ollama_first_thinking_ms",
            "ollama_first_answer_text_ms",
            "load_duration",
            "prompt_eval_duration",
            "eval_duration",
        ):
            self.assertIn(key, metrics)


class WorkspaceToolTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.database = self.root / "workspace.db"
        self.app = create_app({"TESTING": True, "DATABASE": str(self.database)})
        self.client = self.app.test_client()

    def tearDown(self):
        self.temporary.cleanup()

    def test_chat_stream_reports_separate_backend_ttft_stages(self):
        conversation = self.client.post(
            "/api/conversations", json={"first_message": "Hello there"}
        ).get_json()
        captured = {}

        def fake_stream(**kwargs):
            captured.update(kwargs)
            yield {"type": "thinking", "text": "Let me think."}
            yield "Hello"

        with patch.object(chat_blueprint.ollama, "stream_chat", fake_stream):
            response = self.client.post(
                f"/api/conversations/{conversation['id']}/stream",
                json={},
                buffered=True,
            )

        frames = {}
        for frame in response.get_data(as_text=True).strip().split("\n\n"):
            lines = frame.splitlines()
            event_name = next(
                (line[7:] for line in lines if line.startswith("event: ")), None
            )
            data_line = next(
                (line[6:] for line in lines if line.startswith("data: ")), None
            )
            if event_name and data_line:
                frames[event_name] = json.loads(data_line)

        backend = frames["meta"]["backend_timings"]
        self.assertGreaterEqual(backend["request_preparation_ms"], 0)
        self.assertGreaterEqual(backend["context_retrieval_ms"], 0)
        self.assertGreaterEqual(backend["prompt_construction_ms"], 0)
        self.assertGreaterEqual(backend["tool_categories_ms"], 0)
        self.assertGreaterEqual(backend["tool_classification_ms"], 0)
        self.assertGreaterEqual(backend["web_search_detection_ms"], 0)
        self.assertGreaterEqual(backend["first_sse_event_ms"], 0)
        round_metrics = frames["diagnostics"]["ollama_rounds"][0]
        self.assertIsNotNone(round_metrics["ollama_first_thinking_ms"])
        self.assertIsNotNone(round_metrics["ollama_first_answer_text_ms"])
        self.assertIsNotNone(round_metrics["ollama_request_start_ms"])
        self.assertIsNotNone(
            frames["diagnostics"]["backend_timings"]["first_sse_text_generated_ms"]
        )
        system_prompt = captured["messages"][0]["content"]
        self.assertLess(len(system_prompt), 700)
        self.assertNotIn("Calendar tools:", system_prompt)
        self.assertNotIn("WEB RESEARCH POLICY:", system_prompt)
        self.assertNotIn(
            "[Relevant local workspace excerpts]",
            captured["messages"][-1]["content"],
        )

    def test_chat_stream_reuses_prepared_workspace_context(self):
        conversation = self.client.post(
            "/api/conversations",
            json={"first_message": "What do my notes say about router design?"},
        ).get_json()

        def fake_stream(**_kwargs):
            yield "I couldn't find a matching note."

        with (
            patch.object(chat_blueprint, "retrieve_context", wraps=retrieve_context) as retrieve,
            patch.object(chat_blueprint.ollama, "stream_chat", fake_stream),
        ):
            response = self.client.post(
                f"/api/conversations/{conversation['id']}/stream",
                json={},
                buffered=True,
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(retrieve.call_count, 1)

    def test_chat_workspace_listing_fetches_rows_once(self):
        conversation = self.client.post(
            "/api/conversations",
            json={"first_message": "Show me my notes"},
        ).get_json()

        with patch.object(
            chat_blueprint, "workspace_listing_items",
            wraps=chat_blueprint.workspace_listing_items,
        ) as listing:
            response = self.client.post(
                f"/api/conversations/{conversation['id']}/stream",
                json={},
                buffered=True,
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(listing.call_count, 1)

    def test_uncertainty_prefix_is_flushed_on_first_safe_mismatch(self):
        conversation = self.client.post(
            "/api/conversations", json={"first_message": "What is gravity?"}
        ).get_json()
        model_steps = []

        def fake_stream(**_kwargs):
            for chunk in ("As", " a", " result", " is ordinary text."):
                model_steps.append(f"yield:{chunk}")
                yield chunk
                model_steps.append(f"resume:{chunk}")

        with patch.object(chat_blueprint.ollama, "stream_chat", fake_stream):
            response = self.client.post(
                f"/api/conversations/{conversation['id']}/stream",
                json={},
                buffered=False,
            )
            buffer = ""
            emitted = []
            response_chunks = []
            first_token_was_incremental = False
            for chunk in response.response:
                text = chunk.decode("utf-8", "replace") if isinstance(chunk, bytes) else chunk
                response_chunks.append(text)
                buffer += text
                while "\n\n" in buffer:
                    frame, buffer = buffer.split("\n\n", 1)
                    if not frame.startswith("event: token"):
                        continue
                    data_line = next(
                        line[6:] for line in frame.splitlines() if line.startswith("data: ")
                    )
                    emitted.append(json.loads(data_line)["token"])
                    if len(emitted) == 1:
                        first_token_was_incremental = "resume: result" not in model_steps
            response.close()

        self.assertEqual(
            emitted,
            ["As a result", " is ordinary text."],
            "".join(response_chunks),
        )
        self.assertTrue(first_token_was_incremental)

    def test_new_conversation_can_be_created_and_streamed_in_one_request(self):
        captured = []

        def fake_stream(**kwargs):
            captured.append(kwargs)
            yield {"type": "thinking", "text": "Thinking"}
            yield "Hello."

        with patch.object(chat_blueprint.ollama, "stream_chat", fake_stream):
            response = self.client.post(
                "/api/conversations/stream",
                json={"content": "Hello there", "thinking": True},
                buffered=True,
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(captured), 1)
        self.assertEqual(response.headers["X-Conversation-Id"], "1")
        body = response.get_data(as_text=True)
        meta_frame = next(
            frame for frame in body.split("\n\n") if frame.startswith("event: meta")
        )
        meta = json.loads(next(
            line[6:] for line in meta_frame.splitlines() if line.startswith("data: ")
        ))
        self.assertEqual(meta["conversation_id"], 1)
        self.assertGreaterEqual(meta["backend_timings"]["conversation_creation_ms"], 0)
        with self.app.app_context():
            from ultron.db import get_db
            messages = get_db().execute(
                "SELECT role, content FROM messages WHERE conversation_id = ? ORDER BY id",
                (meta["conversation_id"],),
            ).fetchall()
        self.assertEqual(
            [(message["role"], message["content"]) for message in messages],
            [("user", "Hello there"), ("assistant", "Hello.")],
        )

    def test_workspace_context_search_is_skipped_for_plain_chat_only(self):
        self.assertFalse(chat_blueprint._needs_workspace_search_context("Hello there"))
        self.assertFalse(chat_blueprint._needs_workspace_search_context("What causes fog?"))
        self.assertTrue(chat_blueprint._needs_workspace_search_context("Show me my notes"))
        self.assertTrue(chat_blueprint._needs_workspace_search_context("Edit that note"))
        self.assertTrue(chat_blueprint._needs_workspace_search_context("Show me the second one"))
        self.assertTrue(
            chat_blueprint._needs_workspace_search_context(
                "What about it?", prior_user_messages=["Show me my notes"]
            )
        )
        self.assertFalse(
            chat_blueprint._needs_workspace_search_context(
                "What about it?", prior_user_messages=["What causes fog?"]
            )
        )

    def test_ambiguous_workspace_followup_keeps_all_tools_without_search_error(self):
        conversation = self.client.post(
            "/api/conversations", json={"first_message": "Show me the second one"}
        ).get_json()

        def fake_stream(**_kwargs):
            yield "Which item do you mean?"

        with patch.object(chat_blueprint.ollama, "stream_chat", fake_stream):
            response = self.client.post(
                f"/api/conversations/{conversation['id']}/stream",
                json={},
                buffered=True,
            )

        body = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("Which item do you mean?", body)
        self.assertIn("event: done", body)

    def test_workspace_tools_validate_and_persist_local_actions(self):
        document = execute_tool(
            str(self.database),
            "create_document",
            {"title": "Planning", "content": "  first line\nsecond line  "},
        )["document"]
        self.assertEqual(document["content"], "  first line\nsecond line  ")
        self.assertEqual(
            execute_tool(str(self.database), "read_document", {"id": document["id"]})[
                "document"
            ]["title"],
            "Planning",
        )
        edited = execute_tool(
            str(self.database),
            "edit_document",
            {"id": document["id"], "content": "Revised\ncontent"},
        )
        self.assertTrue(edited["updated"])
        self.assertEqual(edited["document"]["content"], "Revised\ncontent")
        self.assertEqual(
            execute_tool(str(self.database), "read_document", {"id": document["id"]})[
                "document"
            ]["content"],
            "Revised\ncontent",
        )
        self.assertEqual(
            execute_tool(str(self.database), "search_workspace", {"query": "Revised"})[
                "documents"
            ][0]["id"],
            document["id"],
        )

        task = execute_tool(
            str(self.database),
            "create_task",
            {"title": "Review plan", "priority": "high", "due_date": "2026-11-12"},
        )["task"]
        self.assertEqual(task["status"], "pending")
        self.assertEqual(
            execute_tool(str(self.database), "read_tasks", {"status": "pending"})[
                "tasks"
            ][0]["title"],
            "Review plan",
        )
        event = execute_tool(
            str(self.database),
            "create_calendar_event",
            {"title": "Review", "date": "2026-11-12", "start_time": "10:30"},
        )["event"]
        events = execute_tool(
            str(self.database),
            "read_calendar_events",
            {"date_from": "2026-11-12", "date_to": "2026-11-12"},
        )["events"]
        self.assertEqual(events[0]["id"], event["id"])
        default_time_event = execute_tool(
            str(self.database),
            "create_calendar_event",
            {"title": "Unscheduled review", "date": "2026-11-13"},
        )["event"]
        self.assertEqual(default_time_event["start_at"], "2026-11-13 09:00:00")

        saved = execute_tool(
            str(self.database),
            "save_memory",
            {"content": "I prefer concise planning notes", "category": "preference"},
        )
        self.assertTrue(saved["saved"])
        self.assertEqual(
            execute_tool(str(self.database), "read_memory", {"query": "planning notes"})[
                "memories"
            ][0]["content"],
            "I prefer concise planning notes",
        )

    def test_workspace_records_can_be_archived_and_restored(self):
        task = execute_tool(
            str(self.database), "create_task", {"title": "Archive candidate"}
        )["task"]
        execute_tool(str(self.database), "archive_task", {"id": task["id"]})
        self.assertEqual(
            execute_tool(str(self.database), "read_tasks", {})["tasks"], []
        )
        self.assertEqual(
            execute_tool(
                str(self.database), "read_tasks", {"include_archived": True}
            )["tasks"][0]["id"],
            task["id"],
        )
        execute_tool(str(self.database), "restore_task", {"id": task["id"]})
        self.assertEqual(
            execute_tool(str(self.database), "read_tasks", {})["tasks"][0]["id"],
            task["id"],
        )

        document = execute_tool(
            str(self.database),
            "create_document",
            {"title": "Archive document", "content": "Content"},
        )["document"]
        execute_tool(str(self.database), "archive_document", {"id": document["id"]})
        self.assertEqual(execute_tool(str(self.database), "list_documents", {})["documents"], [])
        self.assertEqual(
            execute_tool(
                str(self.database), "list_documents", {"include_archived": True}
            )["documents"][0]["id"],
            document["id"],
        )
        execute_tool(
            str(self.database), "restore_document", {"id": document["id"]}
        )
        self.assertEqual(
            execute_tool(str(self.database), "list_documents", {})["documents"][0]["id"],
            document["id"],
        )

    def test_archive_and_restore_cover_projects_calendar_notes_and_research(self):
        project = execute_tool(
            str(self.database), "create_project", {"name": "Archive project"}
        )["project"]
        execute_tool(str(self.database), "archive_project", {"id": project["id"]})
        self.assertEqual(
            execute_tool(
                str(self.database), "read_projects", {"status": "archived"}
            )["projects"][0]["id"],
            project["id"],
        )
        execute_tool(str(self.database), "restore_project", {"id": project["id"]})
        self.assertEqual(
            execute_tool(
                str(self.database), "read_projects", {"status": "active"}
            )["projects"][0]["id"],
            project["id"],
        )

        event = execute_tool(
            str(self.database),
            "create_calendar_event",
            {"title": "Archive event", "date": date.today().isoformat()},
        )["event"]
        execute_tool(
            str(self.database), "archive_calendar_event", {"id": event["id"]}
        )
        self.assertEqual(
            execute_tool(str(self.database), "read_calendar_events", {})["events"],
            [],
        )
        self.assertEqual(
            execute_tool(
                str(self.database),
                "read_calendar_events",
                {"include_archived": True},
            )["events"][0]["id"],
            event["id"],
        )
        execute_tool(
            str(self.database), "restore_calendar_event", {"id": event["id"]}
        )

        note = execute_tool(
            str(self.database), "create_note", {"title": "Archive note", "content": "Text"}
        )["note"]
        execute_tool(str(self.database), "archive_note", {"id": note["id"]})
        self.assertEqual(execute_tool(str(self.database), "read_notes", {})["notes"], [])
        self.assertEqual(
            execute_tool(
                str(self.database), "read_notes", {"view": "archive"}
            )["notes"][0]["id"],
            note["id"],
        )
        execute_tool(str(self.database), "restore_note", {"id": note["id"]})
        self.assertEqual(
            execute_tool(str(self.database), "read_note", {"id": note["id"]})[
                "note"
            ]["id"],
            note["id"],
        )

        report = execute_tool(
            str(self.database),
            "create_report",
            {"title": "Archive report", "prompt": "Question", "content": "Finding"},
        )["report"]
        execute_tool(str(self.database), "archive_report", {"id": report["id"]})
        self.assertEqual(execute_tool(str(self.database), "read_reports", {})["reports"], [])
        self.assertEqual(
            execute_tool(
                str(self.database), "read_reports", {"include_archived": True}
            )["reports"][0]["id"],
            report["id"],
        )
        execute_tool(str(self.database), "restore_report", {"id": report["id"]})

        experience = execute_tool(
            str(self.database),
            "create_experience",
            {
                "title": "Archive experience",
                "original_request": "Organize a workspace",
                "successful_methods": "Group related items",
            },
        )["experience"]
        execute_tool(
            str(self.database), "archive_experience", {"id": experience["id"]}
        )
        self.assertEqual(
            execute_tool(str(self.database), "read_experiences", {})["experiences"],
            [],
        )
        self.assertEqual(
            execute_tool(
                str(self.database),
                "read_experiences",
                {"include_archived": True},
            )["experiences"][0]["id"],
            experience["id"],
        )
        execute_tool(
            str(self.database), "restore_experience", {"id": experience["id"]}
        )

    def test_workspace_mutations_require_verified_backend_success(self):
        conversation = self.client.post(
            "/api/conversations", json={"first_message": "Delete the scheduled task"}
        ).get_json()
        calls = iter((
            '{"ultron_tool":"delete_scheduled_task","arguments":{"id":999999}}',
            "Deleted the scheduled task.",
            "I cannot confirm that deletion.",
        ))

        def model_stream(**kwargs):
            yield next(calls)

        with patch.object(chat_blueprint.ollama, "stream_chat", model_stream):
            response = self.client.post(
                f"/api/conversations/{conversation['id']}/stream",
                json={},
                buffered=True,
            )
        tokens = [
            json.loads(line[6:])["token"]
            for line in response.data.decode().splitlines()
            if line.startswith("data: ") and '"token"' in line
        ]
        self.assertTrue(tokens, response.data.decode())
        self.assertIn("couldn", "".join(tokens).lower())
        self.assertNotIn("deleted", "".join(tokens).lower())

    def test_workspace_file_search_is_bounded_and_skips_hidden_files(self):
        (self.root / "notes.md").write_text("Find the local roadmap", encoding="utf-8")
        (self.root / ".hidden.md").write_text("Find the local roadmap", encoding="utf-8")
        result = execute_tool(
            str(self.database),
            "search_workspace",
            {"query": "local roadmap"},
            workspace_root=str(self.root),
        )
        self.assertEqual([item["path"] for item in result["files"]], ["notes.md"])

    def test_tool_envelope_and_arguments_are_allow_listed(self):
        call = parse_tool_call(
            '{"ultron_tool":"create_task","arguments":{"title":"safe"}}'
        )
        self.assertEqual(call[0], "create_task")
        self.assertEqual(
            parse_tool_call(
                '{"ultrontool":"searchworkspace"} '
                '{"query":"gaming laptop specs"} '
                '{"ultrontool":"searchworkspace"} '
                '{"query":"gaming laptop price"}'
            ),
            (
                "search_workspace",
                {"query": "gaming laptop specs; gaming laptop price"},
            ),
        )
        self.assertEqual(
            parse_tool_call('{"ultron_tool":"search_web"}', fallback_query="local weather"),
            ("web_search", {"query": "local weather"}),
        )
        self.assertIsNone(
            parse_tool_call('{"ultron_tool":"run_shell","arguments":{"command":"id"}}')
        )
        with self.assertRaises(ToolError):
            execute_tool(
                str(self.database),
                "create_task",
                {"title": "unsafe", "command": "id"},
            )
        with self.assertRaises(ToolError):
            execute_tool(
                str(self.database),
                "search_workspace",
                {"query": "notes", "path": "/etc"},
            )

    def test_memory_retrieval_returns_only_relevant_notes(self):
        connection = sqlite3.connect(self.database)
        connection.row_factory = sqlite3.Row
        connection.execute(
            "INSERT INTO memories (content, category, active, created_at, updated_at) "
            "VALUES (?, ?, 1, ?, ?)",
            ("Python answers should be concise", "preference", "2026-11-01", "2026-11-01"),
        )
        connection.execute(
            "INSERT INTO memories (content, category, active, created_at, updated_at) "
            "VALUES (?, ?, 1, ?, ?)",
            ("Favorite music is ambient", "fact", "2026-11-02", "2026-11-02"),
        )
        connection.commit()
        memories = relevant_memories(connection, "Python concise", limit=5)
        connection.close()
        self.assertEqual(len(memories), 1)
        self.assertIn("Python", memories[0]["content"])


class GlobalWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.app = create_app({"TESTING": True, "DATABASE": str(Path(self.temporary.name) / "global.db")})
        self.client = self.app.test_client()

    def test_universal_fts_search_spans_workspace_types(self):
        document = self.client.post("/api/documents", json={"title": "Python handbook", "content": "Python threading and networking reference"}).get_json()["document"]
        self.client.post("/api/conversations", json={"first_message": "We discussed Python networking in the project."})
        self.client.post("/api/tasks", json={"title": "Review Python networking", "due_date": date.today().isoformat()})
        self.client.post("/api/events", json={"title": "Python review", "date": date.today().isoformat(), "description": "Discuss Python networking"})
        self.client.post("/api/memories", json={"content": "Python networking is part of the systems course", "category": "fact"})
        project = self.client.post("/api/projects", json={"name": "Python lab", "description": "Networking exercises"}).get_json()["project"]
        self.client.post(f"/api/projects/{project['id']}/links", json={"type": "document", "id": document["id"]})
        result = self.client.get("/api/search?q=Python").get_json()
        self.assertTrue(result["fts"])
        self.assertTrue({"document", "conversation", "task", "event", "memory", "project"}.issubset({item["type"] for item in result["results"]}))
        self.assertTrue(all(item["href"].startswith("/") and item["snippet"] for item in result["results"]))
        filtered = self.client.get("/api/search?q=Python&type=documents").get_json()["results"]
        self.assertTrue(filtered)
        self.assertEqual({item["type"] for item in filtered}, {"document"})

    def test_first_boot_indexes_existing_workspace_content(self):
        database = Path(self.temporary.name) / "existing.db"
        connection = sqlite3.connect(database)
        schema = Path(__file__).resolve().parents[1] / "ultron" / "schema.sql"
        connection.executescript(schema.read_text(encoding="utf-8"))
        connection.execute("INSERT INTO documents(title,content,created_at,updated_at) VALUES(?,?,?,?)", ("Legacy guide", "Imported Python notes", "2026-01-01", "2026-01-01"))
        connection.commit(); connection.close()
        app = create_app({"TESTING": True, "DATABASE": str(database)})
        with app.app_context():
            from ultron.db import get_db
            result = search_workspace(get_db(), "Python", ["documents"])
        self.assertEqual(result["results"][0]["title"], "Legacy guide")

    def test_search_index_upgrade_rebuilds_existing_fts_rows(self):
        document = self.client.post("/api/documents", json={"title": "Upgrade notes", "content": "FTS upgradeable networking index"}).get_json()["document"]
        with self.app.app_context():
            from ultron.db import get_db
            get_db().execute("UPDATE settings SET value='2' WHERE key='workspace_fts_version'")
            get_db().commit()
        upgraded = create_app({"TESTING": True, "DATABASE": str(Path(self.temporary.name) / "global.db")})
        with upgraded.app_context():
            from ultron.db import get_db
            db = get_db()
            result = search_workspace(db, "networking", ["documents"])
            rows = db.execute("SELECT COUNT(*) FROM workspace_fts WHERE source='document' AND item_id=?", (document["id"],)).fetchone()[0]
        self.assertTrue(result["results"])
        self.assertEqual(rows, 1)

    def test_search_falls_back_to_sqlite_like_without_fts5(self):
        connection = sqlite3.connect(":memory:")
        connection.row_factory = sqlite3.Row
        schema = Path(__file__).resolve().parents[1] / "ultron" / "schema.sql"
        connection.executescript(schema.read_text(encoding="utf-8"))
        connection.execute("INSERT INTO documents(title,content,created_at,updated_at) VALUES(?,?,?,?)", ("Field notes", "Python networking on a small router", "2026-01-01", "2026-01-01"))
        results = search_workspace(connection, "Python router", ["documents"])
        self.assertFalse(results["fts"])
        self.assertEqual(results["results"][0]["title"], "Field notes")
        connection.close()

    def test_explicit_note_requests_return_latest_notes_even_when_older_than_30_days(self):
        with self.app.app_context():
            from ultron.db import get_db
            db = get_db()
            db.execute(
                "INSERT INTO notes(title,content,created_at,updated_at) VALUES(?,?,?,?)",
                ("Old project note", "A useful older note", "2026-09-01", "2026-09-01"),
            )
            db.execute(
                "INSERT INTO notes(title,content,created_at,updated_at) VALUES(?,?,?,?)",
                ("Latest note", "The newest saved note", "2026-12-30", "2026-12-30"),
            )
            db.execute(
                "INSERT INTO documents(title,content,created_at,updated_at) VALUES(?,?,?,?)",
                ("Vision image file", "An unrelated document", "2026-12-31", "2026-12-31"),
            )
            db.commit()
            context = retrieve_context(
                db, "Do I have any recent notes?", max_items=8, max_characters=3500,
                include_memories=False,
            )
        notes = [item for item in context if item["type"] == "note"]
        self.assertEqual([item["title"] for item in notes], ["Latest note", "Old project note"])
        self.assertTrue(all(item["type"] == "note" for item in context))

    def test_explicit_recent_workspace_requests_stay_in_the_requested_tab(self):
        with self.app.app_context():
            from ultron.db import get_db
            db = get_db()
            db.execute(
                "INSERT INTO tasks(title,notes,created_at) VALUES(?,?,?)",
                ("Finish science project", "Prepare the final slides", "2026-12-30"),
            )
            db.execute(
                "INSERT INTO projects(name,description,created_at,updated_at) VALUES(?,?,?,?)",
                ("Science fair", "Build the science fair presentation", "2026-12-29", "2026-12-30"),
            )
            db.execute(
                "INSERT INTO documents(title,content,created_at,updated_at) VALUES(?,?,?,?)",
                ("Editor draft", "Unrelated document content", "2026-12-31", "2026-12-31"),
            )
            db.commit()

            task_context = retrieve_context(
                db, "Show my recent tasks", max_items=8, max_characters=3500,
                include_memories=False,
            )
            project_context = retrieve_context(
                db, "What are my latest projects?", max_items=8, max_characters=3500,
                include_memories=False,
            )
            document_context = retrieve_context(
                db, "Show my recent documents", max_items=8, max_characters=3500,
                include_memories=False,
            )

        self.assertEqual({item["type"] for item in task_context}, {"task"})
        self.assertEqual([item["title"] for item in task_context], ["Finish science project"])
        self.assertEqual({item["type"] for item in project_context}, {"project"})
        self.assertEqual([item["title"] for item in project_context], ["Science fair"])
        self.assertEqual({item["type"] for item in document_context}, {"document"})
        self.assertEqual([item["title"] for item in document_context], ["Editor draft"])

    def test_explicit_recent_workspace_lists_bypass_model_and_use_database_records(self):
        with self.app.app_context():
            from ultron.db import get_db
            db = get_db()
            db.execute(
                "INSERT INTO notes(title,content,created_at,updated_at) VALUES(?,?,?,?)",
                ("Actual saved note", "This note really exists", "2026-12-30", "2026-12-30"),
            )
            db.execute(
                "INSERT INTO documents(title,content,created_at,updated_at) VALUES(?,?,?,?)",
                ("Editor-only file", "This is not a note", "2026-12-31", "2026-12-31"),
            )
            db.execute(
                "INSERT INTO tasks(title,notes,created_at) VALUES(?,?,?)",
                ("Finish science project", "Prepare the slides", "2026-12-30"),
            )
            db.commit()

        notes_conversation = self.client.post(
            "/api/conversations", json={"first_message": "Do I have any recent notes?"}
        ).get_json()
        with patch.object(chat_blueprint.ollama, "stream_chat", side_effect=AssertionError("model should not be called")):
            notes_response = self.client.post(
                f"/api/conversations/{notes_conversation['id']}/stream",
                json={}, buffered=True,
            )
        notes_body = notes_response.get_data(as_text=True)
        self.assertIn("Actual saved note", notes_body)
        self.assertNotIn("Editor-only file", notes_body)

        tasks_conversation = self.client.post(
            "/api/conversations", json={"first_message": "Show my recent tasks"}
        ).get_json()
        with patch.object(chat_blueprint.ollama, "stream_chat", side_effect=AssertionError("model should not be called")):
            tasks_response = self.client.post(
                f"/api/conversations/{tasks_conversation['id']}/stream",
                json={}, buffered=True,
            )
        tasks_body = tasks_response.get_data(as_text=True)
        self.assertIn("Finish science project", tasks_body)
        self.assertNotIn("Actual saved note", tasks_body)
        self.assertNotIn("Editor-only file", tasks_body)

    def test_follow_up_can_delete_the_second_item_from_a_real_workspace_list(self):
        def create_scheduled(title):
            return self.client.post("/api/scheduled-tasks", json={
                "title": title,
                "instruction": "Review project progress",
                "schedule_type": "interval",
                "schedule": {"interval_minutes": 60},
            }).get_json()["task"]

        first = create_scheduled("First real task")
        second = create_scheduled("Second real task")
        conversation = self.client.post(
            "/api/conversations",
            json={"first_message": "Delete the second scheduled task."},
        ).get_json()
        calls = []

        def fake_stream_chat(**kwargs):
            calls.append(kwargs["messages"])
            if len(calls) == 1:
                yield json.dumps({"ultron_tool": "read_scheduled_tasks", "arguments": {}})
            elif len(calls) == 2:
                yield json.dumps({
                    "ultron_tool": "delete_scheduled_task",
                    "arguments": {"target": "Second real task"},
                })
            else:
                yield "Deleted the requested scheduled task."

        with patch.object(chat_blueprint.ollama, "stream_chat", fake_stream_chat):
            response = self.client.post(
                f"/api/conversations/{conversation['id']}/stream",
                json={},
                buffered=True,
            )

        self.assertEqual(response.status_code, 200)
        tasks = self.client.get("/api/scheduled-tasks").get_json()["tasks"]
        self.assertEqual([task["id"] for task in tasks], [first["id"]])
        self.assertIn("Deleted scheduled task “Second real task”.", response.get_data(as_text=True))

    def test_ambiguous_reference_does_not_modify_a_record(self):
        one = execute_tool(str(Path(self.temporary.name) / "global.db"), "create_task", {
            "title": "Review duplicate",
        })["task"]
        two = execute_tool(str(Path(self.temporary.name) / "global.db"), "create_task", {
            "title": "Review duplicate",
        })["task"]
        with self.assertRaisesRegex(ToolError, "Several task records"):
            execute_tool(
                str(Path(self.temporary.name) / "global.db"),
                "delete_task", {},
                context_items=[
                    {"type": "task", "id": one["id"], "title": one["title"]},
                    {"type": "task", "id": two["id"], "title": two["title"]},
                ],
                user_text="Delete that",
            )
        tasks = self.client.get("/api/tasks").get_json()["tasks"]
        self.assertEqual(len(tasks), 2)


    def test_note_write_is_not_confirmed_until_backend_tool_succeeds(self):
        conversation = self.client.post(
            "/api/conversations",
            json={"first_message": "Create a note titled Study plan with content: Review algebra."},
        ).get_json()
        calls = []

        def fake_stream_chat(**kwargs):
            calls.append(kwargs["messages"])
            if len(calls) == 1:
                yield "I've created the note for you."
            elif len(calls) == 2:
                yield json.dumps({
                    "ultron_tool": "create_note",
                    "arguments": {"title": "Study plan", "content": "Review algebra."},
                })
            else:
                yield "Created the Study plan note."

        with patch.object(chat_blueprint.ollama, "stream_chat", fake_stream_chat):
            response = self.client.post(
                f"/api/conversations/{conversation['id']}/stream",
                json={},
                buffered=True,
            )

        body = response.get_data(as_text=True)
        self.assertEqual(len(calls), 3)
        self.assertNotIn("I've created the note for you.", body)
        self.assertIn("Created “Study plan”.", body)
        with self.app.app_context():
            from ultron.db import get_db
            note = get_db().execute(
                "SELECT title, content FROM notes WHERE title = ?",
                ("Study plan",),
            ).fetchone()
        self.assertIsNotNone(note)
        self.assertEqual(note["content"], "Review algebra.")


    def test_calendar_month_question_reads_exact_month_without_model(self):
        today = date.today()
        month_start = today.replace(day=1)
        next_month = (month_start.replace(day=28) + timedelta(days=4)).replace(day=1)
        month_end = next_month - timedelta(days=1)
        previous_month_end = month_start - timedelta(days=1)

        self.client.post(
            "/api/events",
            json={"title": "First day event", "date": month_start.isoformat()},
        )
        self.client.post(
            "/api/events",
            json={"title": "Last day event", "date": month_end.isoformat()},
        )
        self.client.post(
            "/api/events",
            json={"title": "Previous month event", "date": previous_month_end.isoformat()},
        )
        self.client.post(
            "/api/events",
            json={"title": "Next month event", "date": next_month.isoformat()},
        )

        conversation = self.client.post(
            "/api/conversations",
            json={"first_message": "What's on my calendar this month?"},
        ).get_json()
        with patch.object(
            chat_blueprint.ollama,
            "stream_chat",
            side_effect=AssertionError("calendar month reads must bypass the model"),
        ):
            response = self.client.post(
                f"/api/conversations/{conversation['id']}/stream",
                json={},
                buffered=True,
            )

        body = response.get_data(as_text=True)
        self.assertIn("Checking your calendar", body)
        self.assertIn("First day event", body)
        self.assertIn("Last day event", body)
        self.assertNotIn("Previous month event", body)
        self.assertNotIn("Next month event", body)

    def test_short_calendar_period_query_bypasses_model_even_with_attached_document(self):
        today = date.today()
        next_month_start = (today.replace(day=28) + timedelta(days=4)).replace(day=1)
        following_month_start = (next_month_start.replace(day=28) + timedelta(days=4)).replace(day=1)
        self.client.post(
            "/api/events",
            json={"title": "Next month event", "date": next_month_start.isoformat()},
        )
        self.client.post(
            "/api/events",
            json={"title": "Following month event", "date": following_month_start.isoformat()},
        )
        document = self.client.post(
            "/api/documents",
            json={"title": "Calendar context", "content": "This document is unrelated."},
        ).get_json()["document"]
        conversation = self.client.post(
            "/api/conversations",
            json={"first_message": "Events next month", "document_id": document["id"]},
        ).get_json()
        with patch.object(
            chat_blueprint.ollama,
            "stream_chat",
            side_effect=AssertionError("explicit calendar reads must use database records"),
        ):
            response = self.client.post(
                f"/api/conversations/{conversation['id']}/stream",
                json={},
                buffered=True,
            )
        body = response.get_data(as_text=True)
        self.assertIn("Checking your calendar", body)
        self.assertIn("Next month event", body)
        self.assertNotIn("Following month event", body)

    def test_explicit_calendar_period_ranges(self):
        today = date(2027, 1, 1)
        self.assertEqual(
            chat_blueprint._explicit_calendar_read_range("What's on my calendar this month?", today),
            {"date_from": "2027-01-01", "date_to": "2027-01-31"},
        )
        self.assertEqual(
            chat_blueprint._explicit_calendar_read_range("Show my calendar next month", today),
            {"date_from": "2027-02-01", "date_to": "2027-02-28"},
        )
        self.assertEqual(
            chat_blueprint._explicit_calendar_read_range("Events next month", today),
            {"date_from": "2027-02-01", "date_to": "2027-02-28"},
        )
        self.assertEqual(
            chat_blueprint._explicit_calendar_read_range("What events do I have in March 2027?", today),
            {"date_from": "2027-03-01", "date_to": "2027-03-31"},
        )
        self.assertEqual(
            chat_blueprint._explicit_calendar_read_range("My calendar for 2027-02", today),
            {"date_from": "2027-02-01", "date_to": "2027-02-28"},
        )
        self.assertEqual(
            chat_blueprint._explicit_calendar_read_range("What events do I have in May?", today),
            {"date_from": "2027-05-01", "date_to": "2027-05-31"},
        )
        self.assertIsNone(
            chat_blueprint._explicit_calendar_read_range("May I have any calendar events?", today)
        )
        self.assertIsNone(
            chat_blueprint._explicit_calendar_read_range("Create a calendar event this month", today)
        )

    def test_pdf_text_extraction_when_a_lightweight_extractor_exists(self):
        import shutil
        if not shutil.which("pdftotext"):
            self.skipTest("pypdf or pdftotext must be installed for PDF extraction")
        objects = [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 144] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
            b"<< /Length 58 >>\nstream\nBT /F1 12 Tf 20 80 Td (PDF networking reference) Tj ET\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        ]
        pdf = bytearray(b"%PDF-1.4\n")
        offsets = [0]
        for index, obj in enumerate(objects, 1):
            offsets.append(len(pdf)); pdf.extend(f"{index} 0 obj\n".encode()); pdf.extend(obj); pdf.extend(b"\nendobj\n")
        xref = len(pdf); pdf.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
        for offset in offsets[1:]: pdf.extend(f"{offset:010d} 00000 n \n".encode())
        pdf.extend(f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
        text = read_knowledge_file("reference.pdf", bytes(pdf))
        self.assertIn("networking", text.lower())

    def test_project_lifecycle_and_bounded_context_retrieval(self):
        created = self.client.post("/api/projects", json={"name": "Home network", "description": "Router setup", "notes": "Configure the lab network"})
        self.assertEqual(created.status_code, 201)
        project = created.get_json()["project"]
        task = self.client.post("/api/tasks", json={"title": "Update router", "project_id": project["id"]}).get_json()["task"]
        self.assertEqual(task["project_id"], project["id"])
        doc = self.client.post("/api/documents", json={"title": "Router notes", "content": "Configure the home network router safely."}).get_json()["document"]
        self.client.post(f"/api/projects/{project['id']}/links", json={"type": "document", "id": doc["id"]})
        conversation = self.client.post("/api/conversations", json={"first_message": "Home network router setup"}).get_json()
        self.client.post(f"/api/projects/{project['id']}/links", json={"type": "conversation", "id": conversation["id"]})
        details = self.client.get(f"/api/projects/{project['id']}").get_json()["project"]
        self.assertEqual(len(details["tasks"]), 1)
        self.assertEqual(len(details["documents"]), 1)
        self.assertEqual(len(details["conversations"]), 1)
        with self.app.app_context():
            from ultron.db import get_db
            context = retrieve_context(get_db(), "home network status", max_items=4, max_characters=500)
        self.assertTrue(context)
        self.assertLessEqual(sum(len(row["snippet"]) for row in context), 500)
        self.assertTrue(any("Router" in row["title"] for row in context))
        updated = self.client.patch(f"/api/projects/{project['id']}", json={"status": "archived"})
        self.assertEqual(updated.get_json()["project"]["status"], "archived")
        self.assertEqual(self.client.delete(f"/api/projects/{project['id']}").status_code, 200)

    def test_planning_context_includes_event_times_and_task_deadlines(self):
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        self.client.post("/api/events", json={"title": "Design review", "date": tomorrow, "start_time": "14:30", "end_time": "15:15"})
        self.client.post("/api/tasks", json={"title": "Prepare review notes", "due_date": tomorrow, "priority": "high"})
        with self.app.app_context():
            from ultron.db import get_db
            context = retrieve_context(get_db(), "What should I prioritize tomorrow?", max_items=8, max_characters=3500)
        by_title = {item["title"]: item for item in context}
        self.assertEqual(by_title["Design review"]["metadata"]["start_at"], f"{tomorrow} 14:30:00")
        self.assertEqual(by_title["Prepare review notes"]["metadata"]["due_date"], tomorrow)
        self.assertEqual(by_title["Prepare review notes"]["metadata"]["priority"], "high")

    def test_chat_context_respects_the_memory_setting_and_active_state(self):
        active = self.client.post("/api/memories", json={"content": "Networking is my current study topic", "category": "fact"}).get_json()["memory"]
        inactive = self.client.post("/api/memories", json={"content": "Networking is an old study topic", "category": "fact"}).get_json()["memory"]
        self.client.patch(f"/api/memories/{inactive['id']}", json={"active": False})
        with self.app.app_context():
            from ultron.db import get_db
            db = get_db()
            enabled = retrieve_context(db, "networking", include_memories=True)
            disabled = retrieve_context(db, "networking", include_memories=False)
        self.assertIn(active["id"], {item["id"] for item in enabled if item["type"] == "memory"})
        self.assertNotIn(inactive["id"], {item["id"] for item in enabled if item["type"] == "memory"})
        self.assertFalse(any(item["type"] == "memory" for item in disabled))

    def test_workspace_navigation_pages_render(self):
        project = self.client.post("/api/projects", json={"name": "UI project"}).get_json()["project"]
        for route in ("/search?q=networking", "/documents", "/projects", f"/projects?project={project['id']}", "/tasks"):
            response = self.client.get(route)
            self.assertEqual(response.status_code, 200, route)
        sidebar = self.client.get("/search").get_data(as_text=True)
        self.assertIn("Library", sidebar)
        self.assertIn("Document Editor", sidebar)


class LiveOllamaIntegrationTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("ULTRON_LIVE_OLLAMA_TESTS") == "1", "set ULTRON_LIVE_OLLAMA_TESTS=1 to run against local Ollama")
    def test_gemma3_4b_can_create_a_task_through_chat(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        app = create_app({"TESTING": True, "DATABASE": str(Path(temporary.name) / "gemma4b.db")})
        client = app.test_client()
        conversation = client.post(
            "/api/conversations",
            json={
                "first_message": "I need this in my task list: review the 4B integration notes by December 12, 2026.",
                "model": "gemma3:4b",
            },
        ).get_json()
        response = client.post(f"/api/conversations/{conversation['id']}/stream", json={}, buffered=True)
        self.assertEqual(response.status_code, 200)
        tasks = client.get("/api/tasks").get_json()["tasks"]
        self.assertEqual(len(tasks), 1, response.get_data(as_text=True))
        self.assertIn("review", tasks[0]["title"].casefold())
        self.assertIn("integration notes", tasks[0]["title"].casefold())
        self.assertEqual(tasks[0]["due_date"], "2026-12-12")
class ChatBehaviorTests(unittest.TestCase):
    def test_calendar_requests_save_events_through_the_model_tool(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        app = create_app(
            {"TESTING": True, "DATABASE": str(Path(temporary.name) / "model-calendar.db")}
        )
        client = app.test_client()
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        scenarios = (
            (
                "Add a dentist appointment to my calendar tomorrow.",
                "Dentist appointment",
                f"{tomorrow} 09:00:00",
            ),
            (
                "Add Competition Results Announcements on my calendar on 15 November 2026 at 18:00.",
                "Competition Results Announcements",
                "2026-11-15 18:00:00",
            ),
        )
        for prompt, title, start_at in scenarios:
            conversation = client.post(
                "/api/conversations", json={"first_message": prompt}
            ).get_json()
            calls = []

            def fake_stream_chat(_title=title, _start_at=start_at, **kwargs):
                calls.append(kwargs["messages"])
                if len(calls) == 1:
                    yield json.dumps({
                        "ultron_tool": "create_calendar_event",
                        "arguments": {
                            "title": _title,
                            "date": _start_at[:10],
                            "start_time": _start_at[11:16],
                        },
                    })
                else:
                    yield f"Added {_title} to your calendar."

            with patch.object(chat_blueprint.ollama, "stream_chat", fake_stream_chat):
                response = client.post(
                    f"/api/conversations/{conversation['id']}/stream", json={}, buffered=True
                )
            self.assertEqual(response.status_code, 200)
            self.assertIn(f"Added “{title}” to your calendar.", response.get_data(as_text=True))

        events = client.get("/api/events").get_json()["events"]
        self.assertEqual(
            {event["title"]: event["start_at"] for event in events},
            {title: start_at for _, title, start_at in scenarios},
        )

    def test_incomplete_task_schedule_is_clarified_without_creating_a_task(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        app = create_app(
            {"TESTING": True, "DATABASE": str(Path(temporary.name) / "direct-task.db")}
        )
        client = app.test_client()
        conversation = client.post(
            "/api/conversations",
            json={"first_message": "Every Friday, review my project progress."},
        ).get_json()

        with patch.object(
            chat_blueprint.ollama, "stream_chat",
            return_value=iter(["What time should I schedule that review?"]),
        ):
            response = client.post(
                f"/api/conversations/{conversation['id']}/stream", json={}, buffered=True
            )

        body = response.get_data(as_text=True)
        self.assertIn("What time should I schedule that review?", body)
        self.assertEqual(client.get("/api/scheduled-tasks").get_json()["tasks"], [])
        self.assertEqual(client.get("/api/tasks").get_json()["tasks"], [])

    def test_chat_wont_confirm_task_until_a_tool_saves_it(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        app = create_app(
            {"TESTING": True, "DATABASE": str(Path(temporary.name) / "task-confirmation.db")}
        )
        client = app.test_client()
        conversation = client.post(
            "/api/conversations",
            json={"first_message": "Schedule a reminder for tomorrow at 9 AM to review my notes."},
        ).get_json()
        calls = []

        def fake_stream_chat(**kwargs):
            calls.append(kwargs["messages"])
            if len(calls) == 1:
                yield "Okay, I scheduled that reminder."
            elif len(calls) == 2:
                yield "I'll save that now: " + json.dumps({
                    "ultron_tool": "create_scheduled_task",
                    "arguments": {
                        "title": "Review my notes",
                        "instruction": "Remind me to review my notes.",
                        "schedule_type": "once",
                        "schedule": {
                            "date": (date.today() + timedelta(days=1)).isoformat(),
                            "time": "09:00",
                        },
                        "timezone": "Asia/Jakarta",
                    },
                })
            else:
                yield "Scheduled the reminder."

        with patch.object(chat_blueprint.ollama, "stream_chat", fake_stream_chat):
            response = client.post(
                f"/api/conversations/{conversation['id']}/stream", json={}, buffered=True
            )

        body = response.get_data(as_text=True)
        self.assertEqual(len(calls), 3)
        self.assertIn("Scheduled “Review my notes”.", body)
        self.assertNotIn("Okay, I scheduled that reminder.", body)
        self.assertEqual(
            [task["title"] for task in client.get("/api/scheduled-tasks").get_json()["tasks"]],
            ["Review my notes"],
        )
        self.assertTrue(any(
            "The user directly requested a workspace change" in message["content"]
            for message in calls[1]
        ))

    def test_calendar_request_cannot_be_satisfied_by_creating_a_task(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        app = create_app(
            {"TESTING": True, "DATABASE": str(Path(temporary.name) / "calendar-action.db")}
        )
        client = app.test_client()
        day = (date.today() + timedelta(days=1)).isoformat()
        conversation = client.post(
            "/api/conversations",
            json={"first_message": "Add a dentist checkup to my calendar."},
        ).get_json()
        calls = []

        def fake_stream_chat(**kwargs):
            calls.append(kwargs["messages"])
            if len(calls) == 1:
                yield json.dumps({
                    "ultron_tool": "create_task",
                    "arguments": {"title": "Dentist checkup", "due_date": day},
                })
            elif len(calls) == 2:
                yield json.dumps({
                    "ultron_tool": "create_calendar_event",
                    "arguments": {"title": "Dentist checkup", "date": day, "start_time": "10:00"},
                })
            else:
                yield "Added the dentist checkup to your calendar."

        with patch.object(chat_blueprint.ollama, "stream_chat", fake_stream_chat):
            response = client.post(
                f"/api/conversations/{conversation['id']}/stream", json={}, buffered=True
            )

        self.assertEqual(len(calls), 3)
        self.assertEqual(client.get("/api/tasks").get_json()["tasks"], [])
        events = client.get("/api/events").get_json()["events"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["start_at"], f"{day} 10:00:00")
        self.assertIn("Added “Dentist checkup” to your calendar.", response.get_data(as_text=True))

    def test_offline_search_returns_browser_fallback(self):
        reply = chat_blueprint._format_web_search_result(
            "gaming laptop specs",
            {"error": "Internet connection is unavailable.", "offline": True},
        )
        self.assertIn("Try the search in your browser", reply)
        self.assertIn("Web search providers didn't return results", reply)
        self.assertNotIn("cannot reach the internet from its server", reply.lower())
        self.assertIn("https://duckduckgo.com/?q=gaming+laptop+specs", reply)

    def test_explicit_web_search_bypasses_model_tool_formatting(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        app = create_app(
            {
                "TESTING": True,
                "DATABASE": str(Path(temporary.name) / "search.db"),
            }
        )
        client = app.test_client()
        conversation = client.post(
            "/api/conversations",
            json={"first_message": "Can you search online for gaming laptop specs and price?"},
        ).get_json()
        search_results = {
            "source": "web_search",
            "query": "gaming laptop specs and price",
            "results": [{
                "title": "Laptop guide",
                "url": "https://example.com/laptops",
                "snippet": "Compare specifications and prices.",
            }],
            "count": 1,
        }
        with patch.object(chat_blueprint.web_search, "search", return_value=search_results) as search:
            with patch.object(chat_blueprint.ollama, "stream_chat", side_effect=AssertionError):
                response = client.post(
                    f"/api/conversations/{conversation['id']}/stream",
                    json={},
                    buffered=True,
                )
        body = response.get_data(as_text=True)
        search.assert_called_once_with("gaming laptop specs and price", max_results=5)
        self.assertIn("Laptop guide", body)
        self.assertIn("https://example.com/laptops", body)
        self.assertIn("event: done", body)

    def test_specific_factual_questions_search_before_the_model_answers(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        app = create_app(
            {"TESTING": True, "DATABASE": str(Path(temporary.name) / "implicit-search.db")}
        )
        client = app.test_client()
        conversation = client.post(
            "/api/conversations", json={"first_message": "What causes fog?"}
        ).get_json()
        calls = []
        results = {
            "ok": True,
            "query": "What causes fog?",
            "results": [{
                "title": "How fog forms",
                "url": "https://example.com/fog",
                "snippet": "Fog forms when water vapor condenses near the ground.",
            }],
            "count": 1,
        }

        def fake_stream_chat(**kwargs):
            calls.append(kwargs["messages"])
            yield (
                "Fog forms when water vapor condenses near the ground "
                "[source](https://example.com/fog)."
            )

        with patch.object(chat_blueprint.web_search, "search", return_value=results) as search:
            with patch.object(chat_blueprint.ollama, "stream_chat", fake_stream_chat):
                response = client.post(
                    f"/api/conversations/{conversation['id']}/stream",
                    json={},
                    buffered=True,
                )
        body = response.get_data(as_text=True)
        search.assert_called_once_with(
            "What causes fog?", max_results=5
        )
        self.assertEqual(len(calls), 1)
        self.assertIn("WEB RESEARCH POLICY", calls[0][0]["content"])
        self.assertIn("water vapor condenses", calls[0][0]["content"])
        self.assertIn("https://example.com/fog", body)
        self.assertIn("water vapor condenses", body)
        self.assertNotIn("web search providers didn't return results", body.lower())

    def test_ai_prefaced_search_refusal_is_intercepted_before_streaming(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        app = create_app(
            {"TESTING": True, "DATABASE": str(Path(temporary.name) / "prefaced-search.db")}
        )
        client = app.test_client()
        conversation = client.post(
            "/api/conversations",
            json={"first_message": "Is that claim accurate?"},
        ).get_json()
        calls = []
        results = {
            "ok": True,
            "query": "Is that claim accurate?",
            "results": [{
                "title": "How fog forms",
                "url": "https://example.com/fog",
                "snippet": "Fog forms when water vapor condenses near the ground.",
            }],
            "count": 1,
        }

        def fake_stream_chat(**kwargs):
            calls.append(kwargs["messages"])
            if len(calls) == 1:
                yield "As an AI language model,"
                yield " I don't have access to web search."
            else:
                yield "The source says water vapor condenses near the ground."

        with patch.object(chat_blueprint.web_search, "search", return_value=results) as search:
            with patch.object(chat_blueprint.ollama, "stream_chat", fake_stream_chat):
                response = client.post(
                    f"/api/conversations/{conversation['id']}/stream",
                    json={},
                    buffered=True,
                )
        body = response.get_data(as_text=True)
        search.assert_called_once_with(
            "Is that claim accurate?", max_results=5
        )
        self.assertEqual(len(calls), 2)
        self.assertIn("water vapor condenses", calls[1][0]["content"])
        self.assertIn("water vapor condenses", body)
        self.assertNotIn("I don't have access to web search", body)

    def test_recent_year_questions_search_before_the_model_answers(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        app = create_app(
            {"TESTING": True, "DATABASE": str(Path(temporary.name) / "dated-search.db")}
        )
        client = app.test_client()
        question = "Why did the US attack Cuba in 2026?"
        conversation = client.post(
            "/api/conversations", json={"first_message": question}
        ).get_json()
        order = []
        results = {
            "ok": True,
            "query": question,
            "results": [{
                "title": "2026 Cuba reporting",
                "url": "https://example.com/cuba",
                "snippet": "The source does not report a US attack on Cuba in 2026.",
            }],
            "count": 1,
        }

        def fake_search(query, max_results):
            order.append("search")
            self.assertEqual(query, question)
            self.assertEqual(max_results, 5)
            return results

        def fake_stream_chat(**kwargs):
            order.append("model")
            self.assertIn("does not report a US attack", kwargs["messages"][0]["content"])
            yield "I can't verify that premise from the available source."

        with patch.object(chat_blueprint.web_search, "search", side_effect=fake_search):
            with patch.object(chat_blueprint.ollama, "stream_chat", fake_stream_chat):
                response = client.post(
                    f"/api/conversations/{conversation['id']}/stream",
                    json={},
                    buffered=True,
                )
        self.assertEqual(order, ["search", "model"])
        self.assertIn("2026 Cuba reporting", response.get_data(as_text=True))

    def test_named_subject_question_searches_before_model_can_hallucinate(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        app = create_app(
            {"TESTING": True, "DATABASE": str(Path(temporary.name) / "named-search.db")}
        )
        client = app.test_client()
        question = "What is the Qorval theorem?"
        conversation = client.post(
            "/api/conversations", json={"first_message": question}
        ).get_json()
        order = []
        results = {
            "ok": True,
            "query": question,
            "results": [{
                "title": "Qorval theorem overview",
                "url": "https://example.com/qorval",
                "snippet": "The Qorval theorem was introduced by Ada Example.",
            }],
            "count": 1,
        }

        def fake_search(query, max_results):
            order.append("search")
            self.assertEqual(query, question)
            self.assertEqual(max_results, 5)
            return results

        def fake_stream_chat(**kwargs):
            order.append("model")
            self.assertIn("introduced by Ada Example", kwargs["messages"][0]["content"])
            yield "The source says Ada Example introduced the Qorval theorem."

        with patch.object(chat_blueprint.web_search, "search", side_effect=fake_search):
            with patch.object(chat_blueprint.ollama, "stream_chat", fake_stream_chat):
                response = client.post(
                    f"/api/conversations/{conversation['id']}/stream",
                    json={},
                    buffered=True,
                )
        self.assertEqual(order, ["search", "model"])
        self.assertIn("Ada Example", response.get_data(as_text=True))

    def test_recent_year_question_does_not_get_an_unsourced_answer_when_search_is_offline(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        app = create_app(
            {"TESTING": True, "DATABASE": str(Path(temporary.name) / "offline-search.db")}
        )
        client = app.test_client()
        question = "Why did the US attack Cuba in 2026?"
        conversation = client.post(
            "/api/conversations", json={"first_message": question}
        ).get_json()
        offline = {
            "ok": False,
            "query": question,
            "results": [],
            "error": "Internet connection is unavailable.",
            "offline": True,
        }
        with patch.object(chat_blueprint.web_search, "search", return_value=offline):
            with patch.object(
                chat_blueprint.ollama, "stream_chat",
                side_effect=AssertionError("do not answer without search results"),
            ):
                response = client.post(
                    f"/api/conversations/{conversation['id']}/stream",
                    json={},
                    buffered=True,
                )
        body = response.get_data(as_text=True).lower()
        self.assertIn("web search providers didn't return results", body)
        self.assertNotIn("bay of pigs", body)

    def test_chat_allows_productivity_tools_and_blocks_other_tools(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        app = create_app(
            {"TESTING": True, "DATABASE": str(Path(temporary.name) / "chat.db")}
        )
        client = app.test_client()
        conversation = client.post(
            "/api/conversations",
            json={
                "first_message": "Schedule a kite design review every Friday at 9 AM.",
                "model": "gemma3:1b",
            },
        ).get_json()
        captured_messages = []
        call_count = 0
        def fake_stream_chat(**kwargs):
            nonlocal call_count
            captured_messages.append(kwargs["messages"])
            if call_count == 0:
                yield json.dumps({
                    "ultron_tool": "create_scheduled_task",
                    "arguments": {
                        "title": "Kite design review",
                        "instruction": "Review the kite design.",
                        "schedule_type": "weekly",
                        "schedule": {"time": "09:00", "weekdays": [4]},
                        "timezone": "Asia/Jakarta",
                    },
                })
            else:
                yield "Scheduled the kite design review."
            call_count += 1

        with patch.object(chat_blueprint.ollama, "stream_chat", fake_stream_chat):
            response = client.post(
                "/api/conversations/%s/stream" % conversation["id"],
                json={},
                buffered=True,
            )

        body = response.get_data(as_text=True)
        self.assertNotIn("event: tool", body)
        self.assertIn("Registering the scheduled task", body)
        self.assertIn("Scheduled “Kite design review”.", body)
        self.assertIn("event: done", body)
        self.assertNotIn('"ultron_tool"', body)
        system_prompt = next(message["content"] for message in captured_messages[0] if message["role"] == "system")
        self.assertIn("ordinary language", system_prompt)
        self.assertIn("do not ask the user to follow a template", system_prompt)
        self.assertIn("never show it to the user or ask them to repeat a date that way", system_prompt)
        self.assertIn("These tool instructions are internal", system_prompt)
        tasks = client.get("/api/scheduled-tasks").get_json()["tasks"]
        self.assertEqual([task["title"] for task in tasks], ["Kite design review"])

        other_conversation = client.post(
            "/api/conversations",
            json={"first_message": "Create a document", "model": "gemma3:1b"},
        ).get_json()
        with patch.object(
            chat_blueprint.ollama,
            "stream_chat",
            lambda **kwargs: iter([json.dumps({"ultron_tool": "run_shell", "arguments": {"command": "touch should-not-run"}})]),
        ):
            other_response = client.post(
                "/api/conversations/%s/stream" % other_conversation["id"],
                json={},
                buffered=True,
            )
        self.assertIn("couldn't complete", other_response.get_data(as_text=True))
        self.assertEqual(client.get("/api/documents").get_json()["documents"], [])


class ModelDiscoveryTests(unittest.TestCase):
    def test_custom_local_models_are_selectable(self):
        with patch.object(ollama, "list_models", return_value=["gemma3:1b", "hf.co/team/model:3b"]):
            options = ollama.model_options("http://localhost:11434")
        self.assertIn("hf.co/team/model:3b", [option["id"] for option in options])


class ProductivityWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.app = create_app(
            {
                "TESTING": True,
                "DATABASE": str(Path(self.temporary.name) / "workspace.db"),
            }
        )
        self.client = self.app.test_client()

    def tearDown(self):
        self.temporary.cleanup()

    def test_event_reminder_is_scheduled_before_its_start_time(self):
        start = (datetime.now() + timedelta(minutes=5)).replace(second=0, microsecond=0)
        created = self.client.post(
            "/api/events",
            json={
                "title": "Timed event",
                "date": start.date().isoformat(),
                "start_time": start.strftime("%H:%M"),
            },
        ).get_json()["event"]

        notifications = self.client.get("/api/notifications").get_json()["notifications"]
        reminder = next(item for item in notifications if item["source_type"] == "event")
        self.assertEqual(reminder["source_id"], created["id"])
        self.assertEqual(
            reminder["due_at"],
            (start - timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M:%S"),
        )

    def test_document_folder_search_and_ai_suggestion_do_not_overwrite(self):
        folder = self.client.post(
            "/api/document-folders", json={"name": "Research"}
        ).get_json()["folder"]
        document = self.client.post(
            "/api/documents",
            json={
                "title": "Draft",
                "content": "Original draft text",
                "folder_id": folder["id"],
                "format": "markdown",
            },
        ).get_json()["document"]
        result = self.client.get("/api/documents?q=Original&folder=%s" % folder["id"])
        self.assertEqual(result.get_json()["documents"][0]["id"], document["id"])

        def fake_suggestion(**kwargs):
            yield "A polished draft suggestion."

        with patch.object(documents_blueprint.ollama, "stream_chat", fake_suggestion):
            response = self.client.post(
                "/api/documents/%s/assist" % document["id"],
                json={"action": "improve"},
                buffered=True,
            )
        self.assertIn("A polished draft suggestion.", response.get_data(as_text=True))
        stored = self.client.get("/api/documents/%s" % document["id"]).get_json()[
            "document"
        ]
        self.assertEqual(stored["content"], "Original draft text")
        self.assertEqual(stored["folder_id"], folder["id"])

    def test_calendar_views_categories_and_task_categories(self):
        for view in ("month", "week", "day"):
            self.assertEqual(self.client.get("/calendar?view=" + view).status_code, 200)
        event = self.client.post(
            "/api/events",
            json={
                "title": "Study session",
                "date": "2026-11-08",
                "start_time": "16:00",
            },
        ).get_json()["event"]
        self.assertNotIn("category", event)

        task = self.client.post(
            "/api/tasks", json={"title": "Practice", "category": "study"}
        ).get_json()["task"]
        self.assertEqual(task["category"], "study")
        updated = self.client.patch(
            "/api/tasks/%s" % task["id"], json={"category": "work"}
        ).get_json()["task"]
        self.assertEqual(updated["category"], "work")

        default_event = execute_tool(
            self.app.config["DATABASE"],
            "create_calendar_event",
            {"title": "Unclear", "date": "2026-11-08"},
        )["event"]
        self.assertEqual(default_event["start_at"], "2026-11-08 09:00:00")

    def test_dashboard_separates_today_from_upcoming_events(self):
        today = date.today()
        tomorrow = today + timedelta(days=1)
        for title, event_day in (("Today item", today), ("Future item", tomorrow)):
            response = self.client.post(
                "/api/events",
                json={"title": title, "date": event_day.isoformat(), "start_time": "10:00"},
            )
            self.assertEqual(response.status_code, 201)
        page = self.client.get("/")
        self.assertIn(b"Today item", page.data)
        self.assertIn(b"Future item", page.data)
        self.assertNotIn(b"Nothing scheduled today", page.data)




class WebSearchAndFileToolsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.database = self.root / "workspace.db"
        connection = sqlite3.connect(self.database)
        schema = Path(__file__).resolve().parents[1] / "ultron" / "schema.sql"
        connection.executescript(schema.read_text(encoding="utf-8"))
        connection.close()

    def tearDown(self):
        self.temporary.cleanup()

    def test_local_file_read_and_create_tools_restricted_to_workspace(self):
        # Create a file
        created = execute_tool(
            str(self.database),
            "create_local_file",
            {"path": "notes/project.txt", "content": "Ultron local project notes"},
            workspace_root=str(self.root),
        )
        self.assertTrue(created["created"])
        self.assertEqual(created["path"], "notes/project.txt")

        # Read the file
        read_res = execute_tool(
            str(self.database),
            "read_local_file",
            {"path": "notes/project.txt"},
            workspace_root=str(self.root),
        )
        self.assertEqual(read_res["content"], "Ultron local project notes")

        # Reject path traversal
        with self.assertRaises(ToolError):
            execute_tool(
                str(self.database),
                "read_local_file",
                {"path": "../../etc/passwd"},
                workspace_root=str(self.root),
            )

        # Reject forbidden extensions
        with self.assertRaises(ToolError):
            execute_tool(
                str(self.database),
                "create_local_file",
                {"path": "malicious.exe", "content": "bin"},
                workspace_root=str(self.root),
            )

    def test_web_search_and_fetch_tools(self):
        from ultron.services import web_search

        with patch.object(
            web_search,
            "search",
            return_value={"ok": True, "results": [{"title": "Ollama", "url": "https://ollama.com", "snippet": "Local LLMs"}]},
        ):
            res = execute_tool(str(self.database), "web_search", {"query": "ollama"})
            self.assertEqual(len(res["results"]), 1)
            self.assertEqual(res["results"][0]["title"], "Ollama")

        connection = sqlite3.connect(self.database)
        connection.execute(
            "INSERT INTO settings(key,value) VALUES('web_search_enabled','0') "
            "ON CONFLICT(key) DO UPDATE SET value='0'"
        )
        connection.commit()
        connection.close()
        with patch.object(web_search, "search") as search:
            disabled = execute_tool(
                str(self.database), "web_search", {"query": "ollama"}
            )
        search.assert_not_called()
        self.assertTrue(disabled["disabled"])

        with patch.object(
            web_search,
            "fetch_page_text",
            return_value={"ok": True, "text": "Extracted content from page."},
        ):
            fetch_res = execute_tool(str(self.database), "fetch_webpage", {"url": "https://example.com"})
            self.assertEqual(fetch_res["content"], "Extracted content from page.")

    def test_web_search_retries_with_independent_engines_after_a_connection_failure(self):
        from ultron.services import web_search

        matches = [{
            "title": "Trump Phone price",
            "href": "https://example.com/phone",
            "body": "The phone costs $499.",
        }]
        with patch("ddgs.DDGS") as ddgs:
            ddgs.return_value.text.side_effect = [
                TimeoutError("connection timed out"),
                OSError("temporary provider failure"),
                matches,
            ]
            result = web_search.search("Trump Phone price", timeout=5)

        self.assertTrue(result["ok"])
        self.assertEqual(result["results"][0]["title"], "Trump Phone price")
        self.assertEqual(ddgs.call_count, 3)
        self.assertEqual(ddgs.call_args_list[0].kwargs, {"timeout": 5})
        self.assertEqual(ddgs.call_args_list[1].kwargs, {"timeout": 2})
        self.assertEqual(ddgs.call_args_list[2].kwargs, {"timeout": 2})
        self.assertEqual(
            ddgs.return_value.text.call_args_list[0].kwargs["backend"],
            "google,brave,bing",
        )
        self.assertEqual(
            ddgs.return_value.text.call_args_list[1].kwargs["backend"],
            "auto",
        )
        self.assertEqual(
            ddgs.return_value.text.call_args_list[2].kwargs["backend"],
            "google,brave,bing",
        )

    def test_web_search_uses_reachable_engines_before_auto_backend(self):
        from ultron.services import web_search

        matches = [{
            "title": "Trump Phone price",
            "href": "https://example.com/phone",
            "body": "The phone costs $499.",
        }]
        with patch("ddgs.DDGS") as ddgs:
            ddgs.return_value.text.return_value = matches
            result = web_search.search("Trump Phone price", timeout=5)

        self.assertTrue(result["ok"])
        ddgs.assert_called_once_with(timeout=5)
        ddgs.return_value.text.assert_called_once_with(
            "Trump Phone price", max_results=5, backend="google,brave,bing"
        )

    def test_web_search_reports_offline_only_after_all_attempts_fail(self):
        from ultron.services import web_search

        with patch("ddgs.DDGS") as ddgs:
            ddgs.return_value.text.side_effect = [
                TimeoutError("network timed out"),
                OSError("DNS failed"),
                TimeoutError("network timed out again"),
            ]
            result = web_search.search("Trump Phone price")

        self.assertFalse(result["ok"])
        self.assertTrue(result["offline"])
        self.assertEqual(result["error"], "Internet connection is unavailable.")
        self.assertEqual(ddgs.call_count, 3)


class DocumentImportExportAndSettingsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.app = create_app(
            {
                "TESTING": True,
                "DATABASE": str(Path(self.temporary.name) / "workspace.db"),
            }
        )
        self.client = self.app.test_client()

    def tearDown(self):
        self.temporary.cleanup()

    def test_document_import_and_export(self):
        # Import JSON
        res = self.client.post(
            "/api/documents/import",
            json={"title": "Imported Specs", "content": "# Specifications\nLocal first."},
        )
        self.assertEqual(res.status_code, 201)
        doc_id = res.get_json()["document"]["id"]

        # Export single document
        export_res = self.client.get(f"/api/documents/{doc_id}/export")
        self.assertEqual(export_res.status_code, 200)
        self.assertIn("Specifications", export_res.get_data(as_text=True))
        self.assertEqual(export_res.headers["Content-Disposition"], 'attachment; filename="Imported Specs.md"')

        # Export all documents
        export_all = self.client.get("/api/documents/export-all")
        self.assertEqual(export_all.status_code, 200)
        payload = json.loads(export_all.get_data(as_text=True))
        self.assertEqual(payload["count"], 1)

    def test_settings_save_and_backup_restore(self):
        # Save custom theme and preferences
        save_res = self.client.post(
            "/settings",
            data={
                "operator_name": "Commander",
                "ollama_url": "http://localhost:11434",
                "temperature": "0.5",
                "system_prompt": "Custom prompt",
                "use_memory": "1",
                "theme": "nord",
                "accent": "emerald",
                "font": "sans",
                "web_search_enabled": "1",
                "voice_enabled": "1",
                "voice_auto_speak": "0",
                "chat_send_key": "ctrl_enter",
            },
            follow_redirects=True,
        )
        self.assertEqual(save_res.status_code, 200)

        # Verify settings persisted
        with self.app.app_context():
            from ultron.helpers import get_settings
            current = get_settings()
            self.assertEqual(current["theme"], "nord")
            self.assertEqual(current["accent"], "emerald")
            self.assertEqual(current["font"], "sans")
            self.assertEqual(current["chat_send_key"], "ctrl_enter")
            self.assertEqual(current["operator_name"], "Commander")

        # Verify AJAX save response
        ajax_res = self.client.post(
            "/settings",
            data={"operator_name": "Commander 2", "theme": "oled"},
            headers={"Accept": "application/json"},
        )
        self.assertEqual(ajax_res.status_code, 200)
        self.assertTrue(ajax_res.get_json()["ok"])

        # Export JSON backup
        export_res = self.client.get("/settings/export")
        self.assertEqual(export_res.status_code, 200)
        backup_data = export_res.get_data()

        # Add a new task
        self.client.post("/api/tasks", json={"title": "Temporary task before restore"})

        # Restore from backup
        import io
        restore_res = self.client.post(
            "/settings/restore",
            data={"backup_file": (io.BytesIO(backup_data), "backup.json")},
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertEqual(restore_res.status_code, 200)
        self.assertIn(b"Workspace data and settings restored successfully", restore_res.data)

        # Temporary task should be gone
        tasks = self.client.get("/api/tasks").get_json()["tasks"]
        self.assertEqual(len(tasks), 0)

if __name__ == "__main__":
    unittest.main()
