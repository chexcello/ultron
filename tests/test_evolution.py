import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ultron import create_app
from ultron.blueprints import chat as chat_blueprint
from ultron.db import get_db
from ultron.services import evolution
from ultron.services.learning import record_success, retrieve_experiences
from ultron.services.memory_extraction import extract_explicit_memory


class EvolutionIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.database = str(Path(self.temporary.name) / "evolution.db")
        self.app = create_app({"TESTING": True, "DATABASE": self.database})
        self.client = self.app.test_client()

    def tearDown(self):
        self.temporary.cleanup()

    def _insert_memory(self, content, active=1):
        with self.app.app_context():
            db = get_db()
            now = "2027-01-01 10:00:00"
            cursor = db.execute(
                "INSERT INTO memories(content, category, active, created_at, updated_at, approved)"
                " VALUES(?, 'general', ?, ?, ?, 1)",
                (content, active, now, now),
            )
            db.commit()
            return cursor.lastrowid

    def _insert_experience(self, title="Read the task list", tools=("read_tasks",)):
        with self.app.app_context():
            db = get_db()
            now = "2027-01-01 10:00:00"
            cursor = db.execute(
                "INSERT INTO experiences(title, category, original_request, task_description,"
                " execution_steps, tools_used, successful_methods, mistakes_solutions, parameters,"
                " confidence, successful_uses, created_at, updated_at, last_used_at)"
                " VALUES(?, 'general productivity', 'Read my tasks', 'List tasks', '[]', ?,"
                " 'Used the task tool.', '', '{}', 0.7, 1, ?, ?, ?)",
                (title, json.dumps(list(tools)), now, now, now),
            )
            db.commit()
            return cursor.lastrowid

    def _proposals(self):
        with self.app.app_context():
            db = get_db()
            return [
                evolution.serialize_proposal(dict(row))
                for row in db.execute("SELECT * FROM evolution_proposals ORDER BY id").fetchall()
            ]

    def test_experience_retrieval_and_confirmed_reuse(self):
        with self.app.app_context():
            db = get_db()
            item_id = record_success(db, "Create a weekly productivity report from completed tasks", "Weekly productivity report", "general productivity", ["Read completed tasks", "Group results by project"], ["read_tasks"], "Backend confirmed report created.")
            db.commit()
            found = retrieve_experiences(db, "Create another weekly productivity report", limit=1)
            self.assertEqual(found[0]["id"], item_id)
            record_success(db, "Create another weekly productivity report", "Weekly productivity report", "general productivity", ["Reuse confirmed grouping"], ["read_tasks"], "Backend confirmed report created.")
            db.commit()
            self.assertEqual(db.execute("SELECT successful_uses FROM experiences WHERE id=?", (item_id,)).fetchone()[0], 2)

    def test_memory_extraction_is_conservative_and_requires_approval(self):
        with self.app.app_context():
            db = get_db()
            item_id = extract_explicit_memory(db, "I prefer simple document formatting without excessive decoration.")
            self.assertIsNotNone(item_id)
            row = db.execute("SELECT active,approved,category FROM memories WHERE id=?", (item_id,)).fetchone()
            self.assertEqual((row["active"], row["approved"], row["category"]), (0, 0, "preference"))
            self.assertIsNone(extract_explicit_memory(db, "My password is example-secret-123; please remember it."))

    def test_duplicate_memory_evolution_approve_verify_rollback(self):
        keep_id = self._insert_memory("I prefer short answers.")
        duplicate_id = self._insert_memory("I prefer short answers.")
        with self.app.app_context():
            db = get_db()
            result = evolution.analyze(db, trigger="manual", use_model=False)
            self.assertEqual(result["proposals_created"], 1)
            again = evolution.analyze(db, trigger="manual", use_model=False)
            self.assertEqual(again["proposals_created"], 0)
        proposals = self._proposals()
        self.assertEqual(len(proposals), 1)
        proposal = proposals[0]
        self.assertEqual(proposal["action_type"], "archive_duplicate_memories")
        self.assertEqual(proposal["status"], "proposed")
        self.assertEqual(proposal["requires_approval"], 1)
        self.assertTrue(any(item.get("id") == duplicate_id for item in proposal["evidence"]))

        response = self.client.get(f"/api/evolution/proposals/{proposal['id']}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["proposal"]["title"], proposal["title"])

        response = self.client.post(f"/api/evolution/proposals/{proposal['id']}/approve")
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        approved = response.get_json()["proposal"]
        self.assertEqual(approved["status"], "completed")
        self.assertEqual(approved["verified"], 1)
        self.assertEqual(approved["outcome"]["status"], "verified")
        with self.app.app_context():
            db = get_db()
            self.assertEqual(db.execute("SELECT active FROM memories WHERE id=?", (keep_id,)).fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT active FROM memories WHERE id=?", (duplicate_id,)).fetchone()[0], 0)

        response = self.client.post(f"/api/evolution/proposals/{proposal['id']}/rollback")
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertEqual(response.get_json()["proposal"]["status"], "rolled_back")
        with self.app.app_context():
            db = get_db()
            self.assertEqual(db.execute("SELECT active FROM memories WHERE id=?", (duplicate_id,)).fetchone()[0], 1)

    def test_model_proposals_are_validated_and_not_recalled_without_new_signals(self):
        experience_id = self._insert_experience()
        with self.app.app_context():
            db = get_db()
            evolution.record_signal(db, "correction", "No, that is wrong", "Previous reply was incorrect.", "chat")
            signal_id = db.execute("SELECT id FROM evolution_signals").fetchone()[0]
        model_reply = json.dumps({
            "proposals": [
                {
                    "title": "Capture clear preferences from corrections",
                    "category": "configuration",
                    "problem": "Repeated corrections suggest clear preferences.",
                    "why_it_matters": "Repeating the same correction costs time.",
                    "proposed_change": "Enable automatic memory capture.",
                    "expected_benefit": "Preferences are remembered.",
                    "reasoning": "A correction signal was recorded.",
                    "plan": ["Read the setting.", "Set it to 1.", "Read it back."],
                    "action": {"type": "set_setting", "arguments": {"key": "thinking_enabled", "value": "1"}},
                    "evidence_signal_ids": [signal_id],
                },
                {
                    "title": "Run a shell command",
                    "category": "configuration",
                    "problem": "Bad idea.",
                    "why_it_matters": "Unsafe.",
                    "proposed_change": "Run rm -rf.",
                    "expected_benefit": "None.",
                    "action": {"type": "run_shell", "arguments": {"command": "rm -rf /"}},
                    "evidence_signal_ids": [signal_id],
                },
            ]
        })
        calls = []

        def fake_stream(**kwargs):
            calls.append(kwargs)
            yield model_reply

        with self.app.app_context():
            db = get_db()
            with patch.object(evolution.ollama, "list_models", return_value=["qwen3.5:2b"]), \
                 patch.object(evolution.ollama, "stream_chat", side_effect=fake_stream):
                result = evolution.analyze(db, trigger="manual", use_model=True)
                self.assertEqual(result["proposals_created"], 1)
                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0]["model"], "qwen3.5:2b")

                # No new signals: no second model call, no duplicate proposal.
                with patch.object(evolution.ollama, "stream_chat", side_effect=AssertionError("model should not be called")):
                    second = evolution.analyze(db, trigger="manual", use_model=True)
                self.assertEqual(second["proposals_created"], 0)
                self.assertEqual(len(calls), 1)

        proposals = self._proposals()
        self.assertEqual(len(proposals), 1)
        proposal = proposals[0]
        self.assertEqual(proposal["source"], "model")
        self.assertEqual(proposal["action_type"], "set_setting")
        self.assertEqual(proposal["evidence"][0]["id"], signal_id)
        self.assertNotIn("run_shell", json.dumps(proposals))

        with self.app.app_context():
            db = get_db()
            self.assertEqual(db.execute("SELECT value FROM settings WHERE key='thinking_enabled'").fetchone()[0], "0")
        response = self.client.post(f"/api/evolution/proposals/{proposal['id']}/approve")
        self.assertEqual(response.json["proposal"]["status"], "completed")
        with self.app.app_context():
            db = get_db()
            self.assertEqual(db.execute("SELECT value FROM settings WHERE key='thinking_enabled'").fetchone()[0], "1")
        response = self.client.post(f"/api/evolution/proposals/{proposal['id']}/rollback")
        self.assertEqual(response.json["proposal"]["status"], "rolled_back")
        with self.app.app_context():
            db = get_db()
            self.assertEqual(db.execute("SELECT value FROM settings WHERE key='thinking_enabled'").fetchone()[0], "0")

    def test_code_change_proposal_is_manual_and_never_executes(self):
        with self.app.app_context():
            db = get_db()
            evolution.record_signal(db, "correction", "Wrong again", "Repeated correction.", "chat")
            signal_id = db.execute("SELECT id FROM evolution_signals").fetchone()[0]
            before_prompt = db.execute("SELECT value FROM settings WHERE key='system_prompt'").fetchone()[0]
        model_reply = json.dumps({
            "proposals": [{
                "title": "Improve the prompt in source code",
                "category": "code_change",
                "problem": "The prompt template in the source should change.",
                "why_it_matters": "Repeated corrections point to a code-level issue.",
                "proposed_change": "Edit the system prompt template in the source.",
                "expected_benefit": "Fewer corrections.",
                "reasoning": "A real correction signal was recorded.",
                "plan": ["Open the prompt builder.", "Adjust the wording.", "Run tests."],
                "action": {"type": "set_setting", "arguments": {"key": "system_prompt", "value": "hijacked"}},
                "evidence_signal_ids": [signal_id],
            }]
        })

        def fake_stream(**_kwargs):
            yield model_reply

        with self.app.app_context():
            db = get_db()
            with patch.object(evolution.ollama, "list_models", return_value=["qwen3.5:2b"]), \
                 patch.object(evolution.ollama, "stream_chat", side_effect=fake_stream):
                evolution.analyze(db, trigger="manual", use_model=True)
        proposals = self._proposals()
        self.assertEqual(len(proposals), 1)
        proposal = proposals[0]
        self.assertEqual(proposal["action_type"], "manual")
        self.assertEqual(proposal["risk"], "high")
        self.assertEqual(proposal["requires_approval"], 1)
        response = self.client.post(f"/api/evolution/proposals/{proposal['id']}/approve")
        self.assertEqual(response.status_code, 200)
        approved = response.get_json()["proposal"]
        self.assertEqual(approved["status"], "approved")
        self.assertEqual(approved["verified"], 0)
        self.assertIn("does not edit its own code", approved["result"])
        with self.app.app_context():
            db = get_db()
            self.assertEqual(db.execute("SELECT value FROM settings WHERE key='system_prompt'").fetchone()[0], before_prompt)

    def test_repeated_tool_failures_update_experience_and_rollback(self):
        experience_id = self._insert_experience()
        with self.app.app_context():
            db = get_db()
            for _ in range(2):
                evolution.record_signal(db, "tool_failure", "read_tasks", "Task tool failed.", "chat")
            result = evolution.analyze(db, trigger="manual", use_model=False)
            self.assertEqual(result["proposals_created"], 1)
        proposals = self._proposals()
        self.assertEqual(proposals[0]["action_type"], "update_experience")
        self.assertEqual(proposals[0]["category"], "workflow")
        response = self.client.post(f"/api/evolution/proposals/{proposals[0]['id']}/approve")
        self.assertEqual(response.status_code, 200)
        approved = response.get_json()["proposal"]
        self.assertEqual(approved["status"], "completed")
        self.assertEqual(approved["verified"], 1)
        with self.app.app_context():
            db = get_db()
            field = db.execute("SELECT mistakes_solutions FROM experiences WHERE id=?", (experience_id,)).fetchone()[0]
            self.assertIn("Avoid repeating this failure", field)
        response = self.client.post(f"/api/evolution/proposals/{proposals[0]['id']}/rollback")
        self.assertEqual(response.status_code, 200)
        with self.app.app_context():
            db = get_db()
            field = db.execute("SELECT mistakes_solutions FROM experiences WHERE id=?", (experience_id,)).fetchone()[0]
            self.assertEqual(field, "")

    def test_rejected_proposal_and_history_persist_across_restart(self):
        self._insert_memory("Same note.")
        self._insert_memory("Same note.")
        with self.app.app_context():
            db = get_db()
            evolution.analyze(db, trigger="manual", use_model=False)
        proposal = self._proposals()[0]
        response = self.client.post(f"/api/evolution/proposals/{proposal['id']}/reject")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["proposal"]["status"], "rejected")

        restarted = create_app({"TESTING": True, "DATABASE": self.database})
        client = restarted.test_client()
        page = client.get("/evolution").get_data(as_text=True)
        self.assertIn("Overview", page)
        self.assertIn("Pending", page)
        self.assertIn("History", page)
        self.assertIn("evolution-dialog", page)
        self.assertIn(proposal["title"], page)
        history = client.get(f"/api/evolution/proposals/{proposal['id']}").get_json()["proposal"]
        self.assertEqual(history["status"], "rejected")

    def test_sensitive_setting_requires_approval_and_rolls_back(self):
        raw = {
            "title": "Tighten the system prompt",
            "category": "configuration",
            "problem": "Repeated corrections show the prompt is unclear.",
            "why_it_matters": "Clear instructions reduce corrections.",
            "proposed_change": "Update the system prompt.",
            "expected_benefit": "Fewer repeated corrections.",
            "reasoning": "Correction signals were recorded.",
            "plan": ["Read current prompt.", "Set the new prompt.", "Verify."],
            "action": {"type": "set_setting", "arguments": {"key": "system_prompt", "value": "Be concise and clear."}},
            "evidence": [{"kind": "signal", "title": "correction", "detail": "Wrong answer"}],
        }
        proposal = evolution.validate_proposal(raw, source="rules")
        self.assertIsNotNone(proposal)
        self.assertEqual(proposal["risk"], "high")
        self.assertEqual(proposal["requires_approval"], 1)
        with self.app.app_context():
            db = get_db()
            before = db.execute("SELECT value FROM settings WHERE key='system_prompt'").fetchone()[0]
            proposal_id = evolution._insert_proposal(db, proposal)
            db.commit()
        response = self.client.post(f"/api/evolution/proposals/{proposal_id}/approve")
        self.assertEqual(response.json["proposal"]["status"], "completed")
        with self.app.app_context():
            db = get_db()
            self.assertEqual(db.execute("SELECT value FROM settings WHERE key='system_prompt'").fetchone()[0], "Be concise and clear.")
        response = self.client.post(f"/api/evolution/proposals/{proposal_id}/rollback")
        self.assertEqual(response.json["proposal"]["status"], "rolled_back")
        with self.app.app_context():
            db = get_db()
            self.assertEqual(db.execute("SELECT value FROM settings WHERE key='system_prompt'").fetchone()[0], before)

    def test_validation_rejects_unrestricted_actions(self):
        base = {
            "title": "Bad", "category": "configuration", "problem": "p", "why_it_matters": "w",
            "proposed_change": "c", "expected_benefit": "b", "evidence": ["signal"],
        }
        for action in (
            {"type": "run_shell", "arguments": {"command": "id"}},
            {"type": "set_setting", "arguments": {"key": "ollama_url", "value": "http://evil"}},
            {"type": "set_setting", "arguments": {"key": "num_ctx", "value": "not-a-size"}},
            {"type": "archive_duplicate_memories", "arguments": {"unexpected": True}},
        ):
            self.assertIsNone(evolution.validate_proposal({**base, "action": action}, source="rules"))
        self.assertIsNone(evolution.validate_proposal({**base, "category": "unknown", "action": {"type": "manual", "arguments": {}}}, source="rules"))

    def test_periodic_analysis_waits_for_cooldown_and_quiet_chat(self):
        with self.app.app_context():
            db = get_db()
            evolution.record_signal(db, "tool_failure", "read_tasks", "Failed.", "chat")
            with patch.object(evolution, "analyze", return_value={"status": "completed"}) as analyze:
                self.assertIsNotNone(evolution.maybe_run_periodic(db))
                analyze.assert_called_once()
                # A completed run starts the cooldown; a second call is skipped.
                db.execute(
                    "INSERT INTO evolution_runs(trigger,status,started_at,finished_at)"
                    " VALUES('periodic','completed',datetime('now','localtime'),datetime('now','localtime'))"
                )
                db.commit()
                self.assertIsNone(evolution.maybe_run_periodic(db))
            db.execute("DELETE FROM evolution_runs")
            db.execute(
                "INSERT INTO conversations(title, model, created_at, updated_at) VALUES('Chat','qwen3.5:2b',datetime('now','localtime'),datetime('now','localtime'))"
            )
            db.execute(
                "INSERT INTO messages(conversation_id, role, content, created_at) VALUES(last_insert_rowid(), 'user', 'Hi', datetime('now','localtime'))"
            )
            db.commit()
            with patch.object(evolution, "analyze", side_effect=AssertionError("should wait for quiet chat")):
                self.assertIsNone(evolution.maybe_run_periodic(db))

    def test_chat_records_correction_signal_without_extra_model_call(self):
        conversation = self.client.post(
            "/api/conversations", json={"first_message": "Hello there"}
        ).get_json()
        calls = []

        def fake_stream(**kwargs):
            calls.append(kwargs)
            yield "Base answer"

        with patch.object(chat_blueprint.ollama, "stream_chat", side_effect=fake_stream):
            self.client.post(f"/api/conversations/{conversation['id']}/stream", json={}, buffered=True)

        def second_stream(**kwargs):
            calls.append(kwargs)
            yield "Corrected answer"

        with patch.object(chat_blueprint.ollama, "stream_chat", side_effect=second_stream):
            self.client.post(
                f"/api/conversations/{conversation['id']}/stream",
                json={"content": "No, that is wrong. I meant the other option."},
                buffered=True,
            )
        self.assertEqual(len(calls), 2)
        with self.app.app_context():
            db = get_db()
            rows = db.execute("SELECT kind, title, detail FROM evolution_signals WHERE kind='correction'").fetchall()
            self.assertEqual(len(rows), 1)
            self.assertIn("Previous assistant reply: Base answer", rows[0]["detail"])


if __name__ == "__main__":
    unittest.main()
