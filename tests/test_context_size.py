import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ultron import create_app, terminal_agent
from ultron.constants import normalize_num_ctx
from ultron.services import ollama, web_search


class ContextSizeParsingTests(unittest.TestCase):
    def test_accepts_token_counts_and_k_suffix(self):
        self.assertEqual(normalize_num_ctx("16384"), 16384)
        self.assertEqual(normalize_num_ctx("16k"), 16384)
        self.assertEqual(normalize_num_ctx(" 32K "), 32768)

    def test_invalid_or_out_of_range_falls_back(self):
        for value in (None, "", "abc", "1000", "999999"):
            self.assertEqual(normalize_num_ctx(value), 16384)
        self.assertIsNone(normalize_num_ctx("abc", default=None))


class WebContextSizeTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.database = os.path.join(self.temporary.name, "ultron.db")
        self.app = create_app({"TESTING": True, "DATABASE": self.database})
        self.client = self.app.test_client()

    def tearDown(self):
        self.temporary.cleanup()

    def _saved(self):
        with sqlite3.connect(self.database) as db:
            row = db.execute("SELECT value FROM settings WHERE key = 'num_ctx'").fetchone()
        return row[0] if row else None

    def test_settings_page_shows_context_size_with_default_selected(self):
        with patch.object(ollama, "list_models", return_value=[]):
            page = self.client.get("/settings").get_data(as_text=True)
        self.assertIn('name="num_ctx"', page)
        self.assertIn('<option value="16384" selected>', page)
        self.assertIn("16K tokens", page)

    def test_saving_context_size_is_used_for_requests(self):
        response = self.client.post("/settings", data={"num_ctx": "16384", "web_search_enabled": "1"}, headers={"Accept": "application/json"})
        self.assertTrue(response.get_json()["ok"])
        self.assertEqual(self._saved(), "16384")

        seen = {}

        def fake_stream(**kwargs):
            seen.update(kwargs)
            yield "# Title\n\nBody."

        with patch.object(web_search, "search", return_value={"results": [{"title": "S", "url": "https://example.com", "snippet": "s"}]}), \
             patch.object(web_search, "fetch_page_text", return_value={"ok": True, "text": "t"}), \
             patch.object(ollama, "stream_chat", side_effect=fake_stream):
            self.client.post("/api/research", json={"prompt": "x"}).get_data(as_text=True)
        self.assertEqual(seen.get("num_ctx"), 16384)

    def test_invalid_context_size_is_rejected(self):
        response = self.client.post("/settings", data={"num_ctx": "100"}, headers={"Accept": "application/json"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("Context size", response.get_json()["error"])

    def test_save_without_field_keeps_existing_size(self):
        self.client.post("/settings", data={"num_ctx": "32768"}, headers={"Accept": "application/json"})
        self.client.post("/settings", data={"operator_name": "Op"}, headers={"Accept": "application/json"})
        self.assertEqual(self._saved(), "32768")

    def test_stream_chat_sends_requested_size(self):
        captured = {}

        class FakeResponse:
            def __iter__(self):
                return iter([b'{"message":{"content":"hi"},"done":true}\n'])
            def close(self):
                pass
            def __enter__(self):
                return self
            def __exit__(self, *_):
                return False

        def fake_open(_base_url, payload, _timeout):
            captured.update(payload)
            return FakeResponse()

        with patch.object(ollama, "_open_chat_stream", side_effect=fake_open):
            list(ollama.stream_chat("http://x", "m", [], num_ctx=4096))
        self.assertEqual(captured["options"]["num_ctx"], 4096)
        self.assertIs(captured["think"], False)


class AgentContextSizeTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.database = Path(self.temporary.name) / "ultron.db"
        with sqlite3.connect(self.database) as db:
            db.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
        patcher = patch.object(terminal_agent, "_candidate_databases", return_value=(self.database,))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.temporary.cleanup)
        terminal_agent._SESSION_NUM_CTX = None
        self.addCleanup(setattr, terminal_agent, "_SESSION_NUM_CTX", None)
        self.agent = terminal_agent.TerminalAgent("http://localhost:11434", "m")

    def test_defaults_to_16384_and_follows_web_setting(self):
        self.assertEqual(terminal_agent._num_ctx(), 16384)
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO settings VALUES ('num_ctx', '16384')")
        self.assertEqual(terminal_agent._num_ctx(), 16384)

    def test_context_command_saves_shared_setting(self):
        handled, kind, message, _ = terminal_agent._handle_local_command(self.agent, "/context 32k")
        self.assertTrue(handled)
        self.assertEqual(kind, "status")
        self.assertIn("32768", message)
        self.assertEqual(terminal_agent._num_ctx(), 32768)
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT value FROM settings WHERE key='num_ctx'").fetchone()[0], "32768")

    def test_context_command_shows_and_rejects(self):
        _, kind, message, _ = terminal_agent._handle_local_command(self.agent, "/context")
        self.assertEqual(kind, "status")
        self.assertIn("16384", message)
        _, kind, _, _ = terminal_agent._handle_local_command(self.agent, "/context tiny")
        self.assertEqual(kind, "error")

    def test_request_payload_uses_setting(self):
        terminal_agent._handle_local_command(self.agent, "/context 4096")
        captured = {}

        def fake_urlopen(request, timeout=None):
            import json
            captured.update(json.loads(request.data.decode("utf-8")))
            raise OSError("stop")

        with patch.object(terminal_agent.urlrequest, "urlopen", side_effect=fake_urlopen):
            terminal_agent._preload_model("http://localhost:11434", "m")
        self.assertEqual(captured["options"]["num_ctx"], 4096)

    def test_session_flag_does_not_change_shared_setting(self):
        terminal_agent._set_num_ctx(65536, persist=False)
        self.assertEqual(terminal_agent._num_ctx(), 65536)
        with sqlite3.connect(self.database) as db:
            self.assertIsNone(db.execute("SELECT value FROM settings WHERE key='num_ctx'").fetchone())


if __name__ == "__main__":
    unittest.main()
