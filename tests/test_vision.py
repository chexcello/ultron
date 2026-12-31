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
        html = self.client.get("/vision").get_data(as_text=True)
        for marker in ('id="vision-thread"', 'id="vision-quick"', 'id="vision-lightbox"', "data-prompt="):
            self.assertIn(marker, html)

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
