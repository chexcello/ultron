import os
import tempfile
import unittest
from unittest.mock import patch

from ultron import create_app
from ultron.services import ollama, web_search


class ResearchReportTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.app = create_app({"TESTING": True, "DATABASE": os.path.join(self.temporary.name, "ultron.db")})
        self.client = self.app.test_client()

    def tearDown(self):
        self.temporary.cleanup()

    def test_finished_research_report_is_saved_and_searchable(self):
        def fake_stream(**_kwargs):
            yield "# Findings\n"
            yield "Solar output grew [S1]."

        with patch.object(web_search, "search", return_value={"results": [{"title": "Source", "url": "https://example.com", "snippet": "s"}]}), \
             patch.object(web_search, "fetch_page_text", return_value={"ok": True, "text": "page text"}), \
             patch.object(ollama, "stream_chat", side_effect=fake_stream):
            body = self.client.post("/api/research", json={"prompt": "solar growth"}).get_data(as_text=True)

        self.assertIn("event: done", body)
        reports = self.client.get("/api/research-reports").get_json()["reports"]
        self.assertEqual(len(reports), 1)
        report = self.client.get(f"/api/research-reports/{reports[0]['id']}").get_json()["report"]
        self.assertIn("Solar output grew", report["content"])

        with self.app.app_context():
            from ultron.db import get_db
            row = get_db().execute("SELECT content FROM workspace_fts WHERE source='research'").fetchone()
        self.assertIn("Solar output grew", row["content"])


if __name__ == "__main__":
    unittest.main()
