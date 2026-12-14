import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from ultron import create_app
from ultron.services import ollama, web_search
from ultron.services.research_titles import split_report_title


class ResearchReportTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.app = create_app({"TESTING": True, "DATABASE": os.path.join(self.temporary.name, "ultron.db")})
        self.client = self.app.test_client()

    def tearDown(self):
        self.temporary.cleanup()

    def test_finished_research_report_is_saved_and_searchable(self):
        def fake_stream(**_kwargs):
            yield "# Solar Power Growth in 2026\n\n"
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
        self.assertEqual(report["title"], "Solar Power Growth in 2026")
        self.assertNotIn("# Solar Power Growth", report["content"])
        self.assertEqual(report["prompt"], "solar growth")

        with self.app.app_context():
            from ultron.db import get_db
            row = get_db().execute("SELECT content FROM workspace_fts WHERE source='research'").fetchone()
        self.assertIn("Solar output grew", row["content"])

    def test_report_without_heading_falls_back_to_prompt_title(self):
        with patch.object(web_search, "search", return_value={"results": [{"title": "Source", "url": "https://example.com", "snippet": "s"}]}), \
             patch.object(web_search, "fetch_page_text", return_value={"ok": True, "text": "page text"}), \
             patch.object(ollama, "stream_chat", side_effect=lambda **_k: iter(["## Summary\nNo top heading."])):
            self.client.post("/api/research", json={"prompt": "wind growth"}).get_data(as_text=True)
        report = self.client.get("/api/research-reports").get_json()["reports"][0]
        self.assertEqual(report["title"], "wind growth")

    def test_existing_reports_move_heading_into_title_once(self):
        database = self.app.config["DATABASE"]
        connection = sqlite3.connect(database)
        connection.execute(
            "INSERT INTO research_reports (title, prompt, content, created_at) VALUES (?, ?, ?, ?)",
            ("what about tides", "what about tides", "# Tidal Energy Overview\n\n## Key Points\nText.", "2026-01-01 00:00:00"),
        )
        connection.execute("DELETE FROM settings WHERE key='research_titles_v1'")
        connection.commit()
        connection.close()

        create_app({"TESTING": True, "DATABASE": database})
        create_app({"TESTING": True, "DATABASE": database})
        report = self.client.get("/api/research-reports/1").get_json()["report"]
        self.assertEqual(report["title"], "Tidal Energy Overview")
        self.assertTrue(report["content"].startswith("## Key Points"))


class SplitReportTitleTests(unittest.TestCase):
    def test_split(self):
        self.assertEqual(split_report_title("# **Big** Topic #\n\nBody"), ("Big Topic", "Body"))
        self.assertEqual(split_report_title("## Section\nBody"), (None, "## Section\nBody"))
        self.assertEqual(split_report_title("Intro\n# Later"), (None, "Intro\n# Later"))


if __name__ == "__main__":
    unittest.main()
