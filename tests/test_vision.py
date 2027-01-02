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

    def test_preload_model_uses_an_empty_request_with_matching_context(self):
        captured = {}

        class FakeJsonResponse:
            def read(self):
                return b'{"done":true,"done_reason":"load"}'

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        def fake_urlopen(req, timeout=None):
            captured["url"] = req.full_url
            captured["payload"] = json.loads(req.data)
            captured["timeout"] = timeout
            return FakeJsonResponse()

        with mock.patch.object(ollama.urlrequest, "urlopen", fake_urlopen):
            ollama.preload_model("http://x", "qwen3.5:2b", num_ctx="16384", keep_alive="30m")

        self.assertEqual(captured["url"], "http://x/api/generate")
        self.assertEqual(captured["payload"]["model"], "qwen3.5:2b")
        self.assertEqual(captured["payload"]["keep_alive"], "30m")
        self.assertFalse(captured["payload"]["stream"])
        self.assertEqual(captured["payload"]["options"]["num_ctx"], 16384)
        self.assertNotIn("prompt", captured["payload"])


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
        self.assertIn('data-max-image-side="1568"', html_off)
        for marker in ('id="vision-thread"', 'id="vision-quick"', 'id="vision-lightbox"', "data-prompt="):
            self.assertIn(marker, html_off)
        self.assertNotIn('id="vision-thinking"', html_off)

        with mock.patch.object(ollama, "supports_thinking", return_value=True):
            html_on = self.client.get("/vision").get_data(as_text=True)
        self.assertIn('id="vision-thinking"', html_on)
        self.assertIn('aria-pressed="false"', html_on)

    def test_model_warmup_uses_the_selected_vision_model_and_context(self):
        with mock.patch.object(vision_bp.ai_models, "image_model_problem", return_value=None), \
             mock.patch.object(vision_bp.ollama, "preload_model") as preload:
            response = self.client.post("/api/vision/warm")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["model"], "qwen3.5:2b")
        preload.assert_called_once()
        self.assertEqual(preload.call_args.args[1], "qwen3.5:2b")
        self.assertEqual(preload.call_args.kwargs["num_ctx"], "16384")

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

        ollama.clear_capability_cache()
        with mock.patch.object(ollama.urlrequest, "urlopen", return_value=FakeShowResponse(b'{"capabilities":["completion","thinking"]}')):
            self.assertTrue(ollama.supports_thinking("http://x", "qwen3:latest"))
        with mock.patch.object(ollama.urlrequest, "urlopen", return_value=FakeShowResponse(b'{"capabilities":["completion","vision"]}')):
            self.assertFalse(ollama.supports_thinking("http://x", "llava:latest"))
        ollama.clear_capability_cache()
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
