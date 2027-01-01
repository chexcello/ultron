import io
import json
import os
import tempfile
import unittest
from unittest import mock

from ultron import create_app
from ultron.blueprints import vision as vision_bp
from ultron.services import ollama

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64


class FakeResponse:
    def __init__(self, lines):
        self.lines = [json.dumps(line).encode() + b"\n" for line in lines]

    def __enter__(self):
        return iter(self.lines)

    def __exit__(self, *exc):
        return False


class DescribeImageTests(unittest.TestCase):
    def run_describe(self, **kwargs):
        captured = {}

        def fake_urlopen(req, timeout=None):
            captured["payload"] = json.loads(req.data)
            return FakeResponse([{"message": {"content": "Hi"}}, {"done": True}])

        with mock.patch.object(ollama.urlrequest, "urlopen", fake_urlopen):
            tokens = list(ollama.describe_image("http://x", "vis", PNG, "What now?", **kwargs))
        return tokens, captured["payload"]

    def test_single_turn_attaches_image_to_prompt(self):
        tokens, payload = self.run_describe()
        self.assertEqual(tokens, ["Hi"])
        self.assertEqual(len(payload["messages"]), 1)
        self.assertEqual(payload["messages"][0]["content"], "What now?")
        self.assertIn("images", payload["messages"][0])
        self.assertEqual(payload["keep_alive"], ollama.VISION_KEEP_ALIVE)
        self.assertEqual(ollama.VISION_KEEP_ALIVE, "5m")
        self.assertIs(payload["think"], False)

    def test_ocr_and_describe_fall_back_when_model_rejects_think(self):
        from urllib.error import HTTPError

        seen_describe = []
        def fake_describe_urlopen(req, timeout=None):
            payload = json.loads(req.data)
            seen_describe.append(payload)
            if "think" in payload:
                raise HTTPError(req.full_url, 400, "Bad Request", {}, io.BytesIO(b'{"error":"vis does not support thinking"}'))
            return FakeResponse([{"message": {"content": "Ok"}}, {"done": True}])

        with mock.patch.object(ollama.urlrequest, "urlopen", fake_describe_urlopen):
            tokens = list(ollama.describe_image("http://x", "vis", PNG, "Describe"))
        self.assertEqual(tokens, ["Ok"])
        self.assertIs(seen_describe[0]["think"], False)
        self.assertNotIn("think", seen_describe[1])

        seen_ocr = []
        class FakeOcrResponse:
            def __init__(self, body):
                self._body = body
            def read(self):
                return self._body
            def __enter__(self):
                return self
            def __exit__(self, *exc):
                return False

        def fake_ocr_urlopen(req, timeout=None):
            payload = json.loads(req.data)
            seen_ocr.append(payload)
            if "think" in payload:
                raise HTTPError(req.full_url, 400, "Bad Request", {}, io.BytesIO(b'{"error":"ocr does not support thinking"}'))
            return FakeOcrResponse(b'{"message":{"content":"Text"}}')

        with mock.patch.object(ollama.urlrequest, "urlopen", fake_ocr_urlopen):
            text = ollama.ocr_image("http://x", "ocr", PNG)
        self.assertEqual(text, "Text")
        self.assertIs(seen_ocr[0]["think"], False)
        self.assertNotIn("think", seen_ocr[1])

    def test_history_keeps_image_on_first_user_turn(self):
        history = [
            {"role": "user", "content": "Describe it"},
            {"role": "assistant", "content": "A cat"},
        ]
        _, payload = self.run_describe(history=history)
        roles = [m["role"] for m in payload["messages"]]
        self.assertEqual(roles, ["user", "assistant", "user"])
        self.assertIn("images", payload["messages"][0])
        self.assertNotIn("images", payload["messages"][2])
        self.assertEqual(payload["messages"][2]["content"], "What now?")


class ParseHistoryTests(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(vision_bp._parse_history(None), [])
        self.assertEqual(vision_bp._parse_history(""), [])

    def test_invalid(self):
        for raw in ("not json", json.dumps({"role": "user"})):
            with self.assertRaises(ValueError):
                vision_bp._parse_history(raw)
        self.assertEqual(vision_bp._parse_history(json.dumps(["x", 3])), [])

    def test_drops_unknown_roles_and_blank_content(self):
        raw = json.dumps([
            {"role": "system", "content": "ignore me"},
            {"role": "user", "content": "  hi  "},
            {"role": "assistant", "content": ""},
            {"role": "assistant", "content": "hello"},
        ])
        self.assertEqual(vision_bp._parse_history(raw), [
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "hello"},
        ])

    def test_bounds_and_starts_with_user(self):
        turns = []
        for i in range(30):
            turns += [{"role": "user", "content": f"q{i}"}, {"role": "assistant", "content": f"a{i}"}]
        kept = vision_bp._parse_history(json.dumps(turns))
        self.assertLessEqual(len(kept), vision_bp.MAX_HISTORY_TURNS)
        self.assertEqual(kept[0]["role"], "user")
        self.assertEqual(kept[-1]["content"], "a29")

        big = [{"role": "user", "content": "x" * 15000}, {"role": "assistant", "content": "y" * 15000},
               {"role": "user", "content": "q"}, {"role": "assistant", "content": "a"}]
        kept = vision_bp._parse_history(json.dumps(big))
        self.assertLessEqual(sum(len(t["content"]) for t in kept), vision_bp.MAX_HISTORY_CHARS)
        self.assertEqual(kept[0]["role"], "user")


class VisionRouteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = create_app({"TESTING": True, "DATABASE": os.path.join(self.tmp.name, "t.db")})
        self.client = self.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def post(self, **form):
        data = {"image": (io.BytesIO(PNG), "pic.png"), "prompt": "And the colour?"}
        data.update(form)
        return self.client.post("/api/vision/ask", data=data, content_type="multipart/form-data")

    def test_page_renders_conversation_ui(self):
        with mock.patch.object(ollama, "supports_thinking", return_value=False):
            html_off = self.client.get("/vision").get_data(as_text=True)
        for marker in ('id="vision-thread"', 'id="vision-quick"', 'id="vision-lightbox"', "data-prompt="):
            self.assertIn(marker, html_off)
        self.assertNotIn('id="vision-thinking"', html_off)

        with mock.patch.object(ollama, "supports_thinking", return_value=True):
            html_on = self.client.get("/vision").get_data(as_text=True)
        self.assertIn('id="vision-thinking"', html_on)
        self.assertIn('aria-pressed="false"', html_on)

    def test_supports_thinking_checks_ollama_capabilities(self):
        class FakeShowResponse:
            def __init__(self, body):
                self._body = body
            def read(self):
                return self._body
            def __enter__(self):
                return self
            def __exit__(self, *exc):
                return False

        with mock.patch.object(ollama.urlrequest, "urlopen", return_value=FakeShowResponse(b'{"capabilities":["completion","thinking"]}')):
            self.assertTrue(ollama.supports_thinking("http://x", "qwen3:latest"))
        with mock.patch.object(ollama.urlrequest, "urlopen", return_value=FakeShowResponse(b'{"capabilities":["completion","vision"]}')):
            self.assertFalse(ollama.supports_thinking("http://x", "llava:latest"))
        with mock.patch.object(ollama.urlrequest, "urlopen", side_effect=OSError("offline")):
            self.assertFalse(ollama.supports_thinking("http://x", "qwen3:latest"))

    def test_chat_and_settings_hide_thinking_toggle_for_non_thinking_models(self):
        with mock.patch.object(ollama, "list_models", return_value=["llama3.2:latest"]), \
             mock.patch.object(ollama, "supports_thinking", return_value=False):
            chat_html = self.client.get("/chat").get_data(as_text=True)
            settings_html = self.client.get("/settings").get_data(as_text=True)
        self.assertNotIn('id="composer-thinking"', chat_html)
        self.assertNotIn('id="thinking_enabled"', settings_html)

        with mock.patch.object(ollama, "list_models", return_value=["qwen3:latest"]), \
             mock.patch.object(ollama, "supports_thinking", return_value=True):
            chat_html_on = self.client.get("/chat").get_data(as_text=True)
            settings_html_on = self.client.get("/settings").get_data(as_text=True)
        self.assertIn('id="composer-thinking"', chat_html_on)
        self.assertIn('id="thinking_enabled"', settings_html_on)

    def test_thinking_toggle_defaults_off_and_streams_when_enabled(self):
        seen = {}

        def fake(**kwargs):
            seen.update(kwargs)
            if kwargs.get("include_thinking"):
                yield {"type": "thinking", "text": "Looking closely..."}
            yield "Blue."

        with mock.patch.object(ollama, "describe_image", fake):
            body_off = self.post().get_data(as_text=True)
        self.assertIs(seen["think"], False)
        self.assertIs(seen["include_thinking"], False)
        self.assertNotIn("event: thinking", body_off)

        with mock.patch.object(ollama, "describe_image", fake):
            body_on = self.post(thinking="1").get_data(as_text=True)
        self.assertIs(seen["think"], True)
        self.assertIs(seen["include_thinking"], True)
        self.assertIn("event: thinking", body_on)
        self.assertIn("Looking closely...", body_on)
        self.assertIn("event: done", body_on)

    def test_history_is_passed_to_model(self):
        seen = {}

        def fake(**kwargs):
            seen.update(kwargs)
            yield "Blue."

        history = [{"role": "user", "content": "Describe"}, {"role": "assistant", "content": "A sky"}]
        with mock.patch.object(ollama, "describe_image", fake):
            body = self.post(history=json.dumps(history)).get_data(as_text=True)
        self.assertIn("event: done", body)
        self.assertEqual(seen["history"], history)
        self.assertEqual(seen["prompt"], "And the colour?")

    def test_bad_history_is_rejected(self):
        response = self.post(history="{oops")
        self.assertEqual(response.status_code, 400)
        self.assertIn("history", response.get_json()["error"])


if __name__ == "__main__":
    unittest.main()


class TaskModelSettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = create_app({"TESTING": True, "DATABASE": os.path.join(self.tmp.name, "t.db")})
        self.client = self.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def save(self, **form):
        return self.client.post("/settings", data=form, headers={"Accept": "application/json"})

    def test_role_model_options_list_default_first(self):
        installed = [{"id": "llava:7b", "label": "llava:7b", "note": "Installed in Ollama", "installed": True}]
        options = ollama.role_model_options(installed, "custom/ocr", "openbmb/minicpm-ocr1.0")
        self.assertEqual([o["id"] for o in options], ["openbmb/minicpm-ocr1.0:latest", "llava:7b", "custom/ocr:latest"])
        self.assertTrue(options[0]["default"])
        self.assertEqual(options[0]["note"], "Default · not installed")
        self.assertFalse(options[2]["installed"])

    def test_installed_default_with_latest_tag_is_listed_once(self):
        # Ollama reports pulled models as "name:latest".
        installed = [
            {"id": "openbmb/minicpm-ocr1.0:latest", "label": "openbmb/minicpm-ocr1.0:latest",
             "note": "Installed in Ollama", "installed": True},
            {"id": "llava:7b", "label": "llava:7b", "note": "Installed in Ollama", "installed": True},
        ]
        options = ollama.role_model_options(installed, "openbmb/minicpm-ocr1.0", "openbmb/minicpm-ocr1.0")
        self.assertEqual([o["id"] for o in options], ["openbmb/minicpm-ocr1.0:latest", "llava:7b"])
        self.assertEqual(options[0]["note"], "Default")
        self.assertTrue(options[0]["installed"])
        self.assertTrue(options[0]["selected"])

    def test_saved_latest_tag_selects_default(self):
        options = ollama.role_model_options([], "openbmb/minicpm-ocr1.0:latest", "openbmb/minicpm-ocr1.0")
        self.assertEqual([o["id"] for o in options], ["openbmb/minicpm-ocr1.0:latest"])
        self.assertTrue(options[0]["selected"])

    def test_settings_page_lists_default_once_when_installed(self):
        names = ["openbmb/minicpm-ocr1.0:latest", "openbmb/minicpm-v4.6:latest", "gemma3:1b"]
        with mock.patch.object(ollama, "list_models", lambda *a, **k: names):
            page = self.client.get("/settings").get_data(as_text=True)
        start = page.index('id="ocr_model"')
        ocr_select = page[start:page.index("</select>", start)]
        self.assertEqual(ocr_select.count("openbmb/minicpm-ocr1.0"), 2)  # value + label of one option
        self.assertIn('<option value="openbmb/minicpm-ocr1.0:latest" selected>', ocr_select)
        self.assertIn("openbmb/minicpm-ocr1.0:latest — Default<", ocr_select)
        self.assertIn("Install OCR model (openbmb/minicpm-ocr1.0:latest)", page)

    def test_full_model_name_adds_latest_only_without_tag(self):
        self.assertEqual(ollama.full_model_name("openbmb/minicpm-v4.6"), "openbmb/minicpm-v4.6:latest")
        self.assertEqual(ollama.full_model_name("llava:7b"), "llava:7b")
        self.assertEqual(ollama.full_model_name("gemma3:latest"), "gemma3:latest")

    def test_defaults_are_minicpm(self):
        page = self.client.get("/settings").get_data(as_text=True)
        self.assertIn('<option value="openbmb/minicpm-ocr1.0:latest" selected>', page)
        self.assertIn('<option value="openbmb/minicpm-v4.6:latest" selected>', page)
        self.assertIn("openbmb/minicpm-v4.6:latest", self.client.get("/vision").get_data(as_text=True))

    def test_settings_page_has_pickers(self):
        page = self.client.get("/settings").get_data(as_text=True)
        self.assertIn('id="ocr_model"', page)
        self.assertIn('id="vision_model"', page)

    def test_vision_and_ocr_models_are_saved_and_used(self):
        self.assertTrue(self.save(ocr_model="llava:7b", vision_model="qwen2.5vl:3b").get_json()["ok"])
        self.assertIn("qwen2.5vl:3b", self.client.get("/vision").get_data(as_text=True))
        seen = {}

        def fake(**kwargs):
            seen.update(kwargs)
            yield "Ok."

        with mock.patch.object(ollama, "describe_image", fake):
            self.client.post("/api/vision/ask", data={"image": (io.BytesIO(PNG), "p.png"), "prompt": "Hi"},
                             content_type="multipart/form-data").get_data()
        self.assertEqual(seen["model"], "qwen2.5vl:3b")
        with self.app.app_context():
            from ultron.helpers import get_settings
            self.assertEqual(get_settings()["ocr_model"], "llava:7b")

    def test_invalid_model_name_is_rejected(self):
        response = self.save(ocr_model="bad name; rm -rf")
        self.assertEqual(response.status_code, 400)

    def test_missing_field_keeps_saved_model(self):
        self.save(vision_model="qwen2.5vl:3b")
        self.save(operator_name="Op")
        self.assertIn("qwen2.5vl:3b", self.client.get("/vision").get_data(as_text=True))

    def test_pull_allows_full_default_name(self):
        with mock.patch.object(ollama, "pull_model", lambda url, model: iter([{"status": "success"}])), \
                mock.patch.object(ollama, "list_models", lambda *a, **k: []):
            for name in ("openbmb/minicpm-ocr1.0:latest", "openbmb/minicpm-v4.6:latest", "openbmb/minicpm-ocr1.0"):
                self.assertEqual(self.client.post("/api/ollama/pull", json={"model": name}).status_code, 200)

    def test_pull_allows_saved_choice(self):
        self.save(vision_model="qwen2.5vl:3b")
        with mock.patch.object(ollama, "pull_model", lambda url, model: iter([{"status": "success"}])):
            ok = self.client.post("/api/ollama/pull", json={"model": "qwen2.5vl:3b"})
            self.assertEqual(ok.status_code, 200)
        with mock.patch.object(ollama, "list_models", lambda *a, **k: []):
            bad = self.client.post("/api/ollama/pull", json={"model": "random/model"})
        self.assertEqual(bad.status_code, 400)
