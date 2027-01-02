import os
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

from ultron import create_app
from ultron.blueprints import chat as chat_blueprint
from ultron.services import ollama, web_search
from ultron.services.workspace_tools import execute_tool
from ultron.services.research_titles import split_report_title


class ResearchReportTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.app = create_app({"TESTING": True, "DATABASE": os.path.join(self.temporary.name, "ultron.db")})
        self.client = self.app.test_client()

    def tearDown(self):
        self.temporary.cleanup()

    def test_finished_research_report_is_saved_and_searchable(self):
        website = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Solar Power Growth</title><style>body{font-family:system-ui}</style></head>
<body><header><nav><a href="#summary">Summary</a></nav></header><main>
<section id="summary"><h1>Solar Power Growth</h1><p>Solar output grew <a href="https://example.com">[S1]</a>.</p></section>
<section id="sources"><h2>Sources</h2><a href="https://example.com">[S1] Source</a></section>
</main></body></html>"""

        def fake_stream(**_kwargs):
            if "Build a polished" in _kwargs["messages"][0]["content"]:
                yield website
            else:
                yield "# Solar Power Growth in 2026\n\nSolar output grew [S1]."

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
        self.assertTrue(report["website_ready"])
        self.assertIn(
            "<!doctype html>",
            self.client.get(f"/api/research-reports/{report['id']}/website").get_json()["website_html"],
        )

        with self.app.app_context():
            from ultron.db import get_db
            row = get_db().execute("SELECT content FROM workspace_fts WHERE source='research'").fetchone()
        self.assertIn("Solar output grew", row["content"])

        markdown = self.client.get(
            f"/api/research-reports/{report['id']}/export?format=markdown"
        )
        self.assertEqual(markdown.status_code, 200)
        self.assertIn("Solar output grew", markdown.get_data(as_text=True))
        docx = self.client.get(
            f"/api/research-reports/{report['id']}/export?format=docx"
        )
        self.assertEqual(docx.status_code, 200)
        self.assertTrue(docx.data.startswith(b"PK"))

        opened = self.client.get(f"/research/website/{report['id']}")
        self.assertEqual(opened.status_code, 200)
        self.assertIn(b"Solar Power Growth", opened.data)
        self.assertIn("sandbox allow-scripts", opened.headers["Content-Security-Policy"])
        html_export = self.client.get(
            f"/api/research-reports/{report['id']}/export?format=html"
        )
        self.assertEqual(html_export.status_code, 200)
        self.assertTrue(html_export.headers["Content-Disposition"].endswith(".html\""))

        unsafe = website.replace("</body>", '<script src="https://example.net/tracker.js"></script></body>')
        rejected = self.client.patch(
            f"/api/research-reports/{report['id']}",
            json={"website_html": unsafe},
        )
        self.assertEqual(rejected.status_code, 400)

        website = website.replace("Solar Power Growth</title>", "Solar Growth Updated</title>")
        edited = self.client.patch(
            f"/api/research-reports/{report['id']}",
            json={"website_html": website},
        )
        self.assertEqual(edited.status_code, 200)
        reopened = self.client.get(f"/api/research-reports/{report['id']}/website").get_json()
        self.assertIn("Solar Growth Updated", reopened["website_html"])
        self.assertIn("Open website", self.client.get("/research").get_data(as_text=True))

    def test_report_export_rejects_unknown_formats_and_missing_reports(self):
        response = self.client.get("/api/research-reports/999/export?format=pdf")
        self.assertEqual(response.status_code, 404)
        with patch.object(web_search, "search", return_value={"results": [{"title": "Source", "url": "https://example.com", "snippet": "s"}]}), \
             patch.object(web_search, "fetch_page_text", return_value={"ok": True, "text": "page text"}), \
             patch.object(ollama, "stream_chat", side_effect=lambda **_k: iter(["# Report\n\nBody."])):
            self.client.post("/api/research", json={"prompt": "report"}).get_data(as_text=True)
        report_id = self.client.get("/api/research-reports").get_json()["reports"][0]["id"]
        response = self.client.get(f"/api/research-reports/{report_id}/export?format=pdf")
        self.assertEqual(response.status_code, 400)

    def test_incomplete_website_build_preserves_report_and_can_be_retried(self):
        website = """<!doctype html><html lang="en"><head><meta name="viewport" content="width=device-width">
<title>Report</title></head><body><nav><a href="#main">Main</a></nav><main>
<section id="main"><h1>Report</h1><p>Finding <a href="https://example.com">[S1]</a>.</p></section>
<section><h2>Sources</h2><a href="https://example.com">[S1] Source</a></section>
</main></body></html>"""

        with patch.object(web_search, "search", return_value={"results": [{"title": "Source", "url": "https://example.com", "snippet": "s"}]}), \
             patch.object(web_search, "fetch_page_text", return_value={"ok": True, "text": "page text"}), \
             patch.object(ollama, "stream_chat", side_effect=lambda **_k: iter(["# Report\n\nFinding [S1]."])):
            body = self.client.post("/api/research", json={"prompt": "report"}).get_data(as_text=True)
        self.assertIn('"website_ready": false', body)
        report_id = self.client.get("/api/research-reports").get_json()["reports"][0]["id"]
        report = self.client.get(f"/api/research-reports/{report_id}").get_json()["report"]
        self.assertTrue(report["content"].startswith("Finding"))
        self.assertFalse(report["website_ready"])

        outputs = iter([["not complete HTML"], [website]])

        def fake_build(**_kwargs):
            return iter(next(outputs))

        with patch.object(ollama, "stream_chat", side_effect=fake_build) as build:
            body = self.client.post(f"/api/research-reports/{report_id}/website").get_data(as_text=True)
        self.assertIn("event: done", body)
        self.assertIn("Repairing the website structure", body)
        self.assertEqual(build.call_count, 2)
        self.assertIn('"website_url": "/research/website/', body)
        self.assertEqual(
            self.client.get(f"/research/website/{report_id}").status_code,
            200,
        )

    def test_editing_a_report_invalidates_its_derived_website(self):
        report = execute_tool(
            self.app.config["DATABASE"],
            "create_report",
            {"title": "Topic", "prompt": "Question", "content": "Finding"},
        )["report"]
        report_id = report["id"]
        website = """<!doctype html><html lang="en"><head><meta name="viewport" content="width=device-width">
<title>Topic</title></head><body><nav><a href="#topic">Topic</a></nav><main>
<section id="topic"><h1>Topic</h1></section></main></body></html>"""
        self.assertEqual(
            self.client.patch(
                f"/api/research-reports/{report_id}", json={"website_html": website}
            ).status_code,
            200,
        )

        execute_tool(
            self.app.config["DATABASE"],
            "update_report",
            {"id": report_id, "content": "Changed finding"},
        )
        report = self.client.get(f"/api/research-reports/{report_id}").get_json()["report"]
        self.assertFalse(report["website_ready"])
        self.assertEqual(self.client.get(f"/research/website/{report_id}").status_code, 404)

    def test_legacy_saved_websites_get_spacing_normalized_when_opened_or_exported(self):
        report = execute_tool(
            self.app.config["DATABASE"],
            "create_report",
            {"title": "Topic", "prompt": "Question", "content": "Finding"},
        )["report"]
        website = """<!doctype html><html><head><title>Topic</title></head>
<body style="margin:24px"><nav></nav><main><section><p>Finding.</p></section></main></body></html>"""
        with self.app.app_context():
            from ultron.db import get_db
            db = get_db()
            db.execute("UPDATE research_reports SET website_html = ? WHERE id = ?", (website, report["id"]))
            db.commit()

        opened = self.client.get(f"/research/website/{report['id']}")
        api = self.client.get(f"/api/research-reports/{report['id']}/website").get_json()
        exported = self.client.get(f"/api/research-reports/{report['id']}/export?format=html")
        for html in (opened.get_data(as_text=True), api["website_html"], exported.get_data(as_text=True)):
            self.assertIn('id="ultron-research-spacing"', html)
            self.assertIn("body{margin:0!important", html)

    def test_searches_run_concurrently_and_tracking_variants_are_deduplicated(self):
        barrier = threading.Barrier(2)
        search_calls = []
        search_lock = threading.Lock()

        def fake_search(search_query, **_kwargs):
            barrier.wait(timeout=2)
            with search_lock:
                search_calls.append(search_query)
            url = (
                "https://example.com/report?utm_source=second#section"
                if "evidence sources" in search_query
                else "https://example.com/report?utm_source=first#top"
            )
            return {"results": [{"title": "Source", "url": url, "snippet": "snippet"}]}

        with patch.object(web_search, "search", side_effect=fake_search), \
             patch.object(web_search, "fetch_page_text", return_value={"ok": True, "text": "source text"}) as fetch, \
             patch.object(ollama, "stream_chat", side_effect=lambda **_k: iter(["# Report\n\nClaim [S1]."])):
            body = self.client.post("/api/research", json={"prompt": "solar"}).get_data(as_text=True)
        self.assertIn("event: done", body)
        self.assertEqual(len(search_calls), 2)
        fetch.assert_called_once()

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


class ResearchSourceDeduplicationTests(unittest.TestCase):
    def test_tracking_and_fragment_variants_share_a_canonical_key(self):
        first = chat_blueprint._research_url_key(
            "HTTPS://Example.COM/story/?utm_source=search&b=2&a=1#findings"
        )
        second = chat_blueprint._research_url_key(
            "https://example.com/story?a=1&b=2"
        )
        self.assertEqual(first, second)


class ResearchWebsiteValidationTests(unittest.TestCase):
    def test_spacing_is_normalized_even_when_a_site_defines_its_own_theme(self):
        website = """<!doctype html><html lang="en"><head><meta name="viewport" content="width=device-width">
<title>Topic</title><style>body{background:#121212;margin:28px}main p{margin:2rem 0}</style></head>
<body><nav><a href="#summary">Summary</a></nav><main><section id="summary"><h1>Topic</h1>
<p>First paragraph.</p><p>Second paragraph.</p></section><section><h2>Sources</h2></section></main></body></html>"""

        validated = chat_blueprint.validate_research_website(website)
        self.assertIn("id=\"ultron-research-spacing\"", validated)
        self.assertIn("body{margin:0!important;line-height:1.65!important;}", validated)
        self.assertNotIn("id=\"ultron-dark-base\"", validated)
        self.assertEqual(
            chat_blueprint.validate_research_website(validated).count("id=\"ultron-research-spacing\""),
            1,
        )

    def test_missing_main_wrapper_is_repaired_without_changing_citations(self):
        source_url = "https://example.com/source"
        report = f"Finding [S1].\n\n## Sources\n\n- [S1]({source_url}) — Source"
        website = f"""<!doctype html><html lang="en"><head><meta name="viewport" content="width=device-width">
<title>Topic</title></head><body><header><nav><a href="#summary">Summary</a></nav></header>
<section id="summary"><p>Finding <a href="{source_url}">[S1]</a>.</p></section>
<footer><a href="{source_url}">[S1] Source</a></footer></body></html>"""

        validated = chat_blueprint.validate_research_website(website, report)
        self.assertIn("<main>", validated)
        self.assertIn(f'href="{source_url}"', validated)

    def test_missing_navigation_is_built_from_section_headings(self):
        website = """<!doctype html><html lang="en"><head><meta name="viewport" content="width=device-width">
<title>Topic</title></head><body><header><h1>Topic</h1></header>
<section><h2>Overview</h2><p>First section.</p></section>
<section><h2>Tradeoffs</h2><p>Second section.</p></section></body></html>"""

        validated = chat_blueprint.validate_research_website(website)
        self.assertIn('<nav aria-label="On this page"', validated)
        self.assertIn('href="#research-section-1">Overview</a>', validated)
        self.assertIn('id="research-section-2"', validated)

    def test_missing_report_citations_are_added_as_verified_source_links(self):
        source_url = "https://example.com/source?utm_source=research"
        report = f"Finding [S1].\n\n## Sources\n\n- [S1]({source_url}) — Original"
        website = """<!doctype html><html lang="en"><head><meta name="viewport" content="width=device-width">
<title>Topic</title></head><body><header><nav></nav></header><main><section><h2>Overview</h2>
<p>Finding.</p></section></main></body></html>"""

        validated = chat_blueprint.validate_research_website(website, report)
        self.assertIn(f'href="{source_url}"', validated)
        self.assertIn("[S1]", validated)
        self.assertIn("Original", validated)


class SplitReportTitleTests(unittest.TestCase):
    def test_split(self):
        self.assertEqual(split_report_title("# **Big** Topic #\n\nBody"), ("Big Topic", "Body"))
        self.assertEqual(split_report_title("## Section\nBody"), (None, "## Section\nBody"))
        self.assertEqual(split_report_title("Intro\n# Later"), (None, "Intro\n# Later"))


if __name__ == "__main__":
    unittest.main()
