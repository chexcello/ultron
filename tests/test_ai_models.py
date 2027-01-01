"""The unified AI model: one Qwen3.5 model for chat, vision and OCR."""

import io
import os
import sqlite3
import tempfile
import threading
import unittest
from unittest import mock

from ultron import create_app
from ultron.blueprints import chat as chat_blueprint
from ultron.constants import AI_MODEL_LINEUP, DEFAULT_MODEL, DEFAULT_SETTINGS
from ultron.services import ai_models, image_prep, ollama

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64
VISION = frozenset({"completion", "vision", "thinking"})
TEXT_ONLY = frozenset({"completion"})


def _png(width, height):
    import pymupdf
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, width, height), 0)
    pixmap.clear_with(255)
    return pixmap.tobytes("png")


class AppCase(unittest.TestCase):
    installed = []
    capabilities = VISION

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "t.db")
        self.patches = [
            mock.patch.object(ollama, "list_models", lambda *a, **k: list(self.installed)),
            mock.patch.object(ollama, "model_capabilities", lambda *a, **k: self.capabilities),
            mock.patch.object(ollama, "unload_model", mock.Mock(return_value=True)),
        ]
        for patch in self.patches:
            patch.start()
        self.app = create_app({"TESTING": True, "DATABASE": self.db_path})
        self.client = self.app.test_client()

    def tearDown(self):
        for patch in reversed(self.patches):
            patch.stop()
        self.tmp.cleanup()

    def settings(self):
        with self.app.app_context():
            from ultron.helpers import clear_settings_cache, get_settings
            clear_settings_cache()
            return get_settings()

    def save(self, **form):
        return self.client.post("/settings", data=form, headers={"Accept": "application/json"})

    def restart(self):
        self.app = create_app({"TESTING": True, "DATABASE": self.db_path})
        self.client = self.app.test_client()

    def vision_model_used(self):
        seen = {}

        def fake(**kwargs):
            seen.update(kwargs)
            yield "A cat."

        with mock.patch.object(ollama, "describe_image", fake):
            body = self.client.post("/api/vision/ask", data={"image": (io.BytesIO(PNG), "p.png"), "prompt": "Hi"},
                                    content_type="multipart/form-data").get_data(as_text=True)
        return seen, body

    def ocr_model_used(self):
        seen = {}

        def fake(base_url, model, image, mime="image/png", **kwargs):
            seen.update(kwargs, model=model)
            return "Invoice 42"

        with mock.patch.object(ollama, "ocr_image", fake):
            response = self.client.post("/api/documents/import", data={"file": (io.BytesIO(PNG), "scan.png")},
                                        content_type="multipart/form-data")
        return seen, response

    def chat_model_used(self):
        conversation = self.client.post("/api/conversations", json={"first_message": "Hello"}).get_json()
        seen = {}

        def fake_stream(**kwargs):
            seen.update(kwargs)
            yield "Hi"

        with mock.patch.object(chat_blueprint.ollama, "stream_chat", fake_stream):
            body = self.client.post(f"/api/conversations/{conversation['id']}/stream", json={}, buffered=True)
            body.get_data()
        return seen, conversation


class LineupTests(unittest.TestCase):
    def test_lineup_is_the_three_qwen35_tiers_with_2b_default(self):
        self.assertEqual([m["id"] for m in AI_MODEL_LINEUP], ["qwen3.5:2b", "qwen3.5:4b", "qwen3.5:9b"])
        self.assertEqual(DEFAULT_MODEL, "qwen3.5:2b")
        self.assertTrue(AI_MODEL_LINEUP[0]["recommended"])
        self.assertEqual(DEFAULT_SETTINGS["ocr_model"], "")
        self.assertEqual(DEFAULT_SETTINGS["vision_model"], "")

    def test_every_task_resolves_to_the_ai_model(self):
        settings = {"default_model": "qwen3.5:4b", "ocr_model": "", "vision_model": ""}
        for task in ("chat", "vision", "ocr"):
            self.assertEqual(ai_models.task_model(settings, task), "qwen3.5:4b")
            self.assertEqual(ai_models.keep_alive(settings, task), ollama.DEFAULT_KEEP_ALIVE)
        self.assertEqual(ai_models.specialist_models(settings), ())

    def test_legacy_override_keeps_its_model_and_old_keep_alive(self):
        settings = {"default_model": "gemma3:1b", "ocr_model": "openbmb/minicpm-ocr1.0", "vision_model": "gemma3:1b:latest"}
        self.assertEqual(ai_models.task_model(settings, "ocr"), "openbmb/minicpm-ocr1.0")
        self.assertEqual(ai_models.keep_alive(settings, "ocr"), ollama.OCR_KEEP_ALIVE)
        # "gemma3:1b:latest" isn't a valid distinct override; vision uses the AI model.
        self.assertEqual(ai_models.task_model(settings, "vision"), "gemma3:1b")
        self.assertEqual(ai_models.specialist_models(settings), ("openbmb/minicpm-ocr1.0",))

    def test_selector_lists_tiers_then_other_installed_then_saved(self):
        options = ai_models.selector_options(["qwen3.5:2b", "llama3.2:latest"], "custom/model")
        self.assertEqual([o["id"] for o in options],
                         ["qwen3.5:2b", "qwen3.5:4b", "qwen3.5:9b", "llama3.2:latest", "custom/model"])
        self.assertEqual(options[0]["label"], "Qwen3.5 2B (Recommended)")
        self.assertTrue(options[0]["installed"])
        self.assertIn("Not installed", options[1]["note"])
        self.assertTrue(options[-1]["selected"])

    def test_image_problem_only_when_ollama_says_no_vision(self):
        with mock.patch.object(ollama, "model_capabilities", return_value=TEXT_ONLY):
            self.assertIn("can't read images", ai_models.image_model_problem("http://x", "gemma3:1b"))
        with mock.patch.object(ollama, "model_capabilities", return_value=VISION):
            self.assertIsNone(ai_models.image_model_problem("http://x", "qwen3.5:2b"))
        with mock.patch.object(ollama, "model_capabilities", return_value=None):
            self.assertIsNone(ai_models.image_model_problem("http://x", "qwen3.5:2b"))

    def test_full_model_name_adds_latest_only_without_tag(self):
        self.assertEqual(ollama.full_model_name("openbmb/minicpm-v4.6"), "openbmb/minicpm-v4.6:latest")
        self.assertEqual(ollama.full_model_name("qwen3.5:2b"), "qwen3.5:2b")


class FreshInstallTests(AppCase):
    def test_fresh_install_uses_qwen35_2b_for_everything(self):
        settings = self.settings()
        self.assertEqual(settings["default_model"], "qwen3.5:2b")
        self.assertEqual(self.vision_model_used()[0]["model"], "qwen3.5:2b")
        seen, response = self.ocr_model_used()
        self.assertEqual(response.status_code, 201, response.get_data(as_text=True))
        self.assertEqual(seen["model"], "qwen3.5:2b")
        self.assertEqual(self.chat_model_used()[0]["model"], "qwen3.5:2b")

    def test_settings_page_has_one_ai_model_picker(self):
        page = self.client.get("/settings").get_data(as_text=True)
        self.assertIn('id="default_model"', page)
        self.assertNotIn('id="ocr_model"', page)
        self.assertNotIn('id="vision_model"', page)
        self.assertIn('<option value="qwen3.5:2b" selected>Qwen3.5 2B (Recommended)', page)
        self.assertIn("Qwen3.5 4B (For stronger hardware)", page)
        self.assertIn("Qwen3.5 9B (For high-end hardware)", page)
        for entry in AI_MODEL_LINEUP:
            self.assertIn(f'data-ai-model="{entry["id"]}" data-state="not_installed"', page)
            self.assertIn(entry["memory"], page)
        self.assertIn("isn't installed yet", page)
        self.assertNotIn("Separate models from an earlier setup", page)

    def test_uninstalled_saved_model_is_never_replaced(self):
        self.installed = ["llama3.2:latest"]
        for path in ("/", "/chat", "/settings", "/research"):
            self.assertEqual(self.client.get(path).status_code, 200, path)
        self.assertEqual(self.settings()["default_model"], "qwen3.5:2b")

    def test_nothing_downloads_without_a_click(self):
        with mock.patch.object(ollama, "pull_model") as pull:
            self.client.get("/settings")
            self.client.get("/")
            self.save(default_model="qwen3.5:9b")
        pull.assert_not_called()


class SwitchingTests(AppCase):
    installed = ["qwen3.5:2b", "qwen3.5:4b", "qwen3.5:9b"]

    def test_switching_updates_chat_vision_and_ocr_and_persists(self):
        self.chat_model_used()  # a conversation started on 2B
        for model in ("qwen3.5:4b", "qwen3.5:9b"):
            self.assertTrue(self.save(default_model=model).get_json()["ok"])
            self.restart()
            self.assertEqual(self.settings()["default_model"], model)
            self.assertEqual(self.vision_model_used()[0]["model"], model)
            self.assertEqual(self.ocr_model_used()[0]["model"], model)
            seen, conversation = self.chat_model_used()
            self.assertEqual(seen["model"], model)

    def test_existing_conversation_follows_the_new_model(self):
        conversation = self.client.post("/api/conversations", json={"first_message": "Hi"}).get_json()
        self.save(default_model="qwen3.5:4b")
        seen = {}

        def fake_stream(**kwargs):
            seen.update(kwargs)
            yield "Hi"

        with mock.patch.object(chat_blueprint.ollama, "stream_chat", fake_stream):
            self.client.post(f"/api/conversations/{conversation['id']}/stream", json={}, buffered=True).get_data()
        self.assertEqual(seen["model"], "qwen3.5:4b")
        connection = sqlite3.connect(self.db_path)
        stored = connection.execute("SELECT model FROM conversations WHERE id = ?", (conversation["id"],)).fetchone()[0]
        connection.close()
        self.assertEqual(stored, "qwen3.5:4b")
        page = self.client.get(f"/chat/{conversation['id']}").get_data(as_text=True)
        self.assertIn("qwen3.5:4b", page)

    def test_switching_releases_the_previous_model(self):
        self.save(default_model="qwen3.5:4b")
        ollama.unload_model.assert_called_once()
        self.assertEqual(ollama.unload_model.call_args.args[1], "qwen3.5:2b")
        ollama.unload_model.reset_mock()
        self.save(operator_name="Op")
        ollama.unload_model.assert_not_called()

    def test_all_tasks_share_keep_alive_and_context_so_one_copy_loads(self):
        self.save(num_ctx="16384")
        vision, _ = self.vision_model_used()
        ocr, _ = self.ocr_model_used()
        chat, _ = self.chat_model_used()
        self.assertEqual(vision["keep_alive"], ollama.DEFAULT_KEEP_ALIVE)
        self.assertEqual(ocr["keep_alive"], ollama.DEFAULT_KEEP_ALIVE)
        self.assertEqual(int(vision["num_ctx"]), int(ocr["num_ctx"]))
        self.assertEqual(int(chat["num_ctx"]), int(vision["num_ctx"]))

    def test_invalid_model_name_is_rejected(self):
        response = self.save(default_model="bad name; rm -rf")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.settings()["default_model"], "qwen3.5:2b")


class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "t.db")

    def tearDown(self):
        self.tmp.cleanup()

    def legacy_install(self, values):
        create_app({"TESTING": True, "DATABASE": self.db_path})
        connection = sqlite3.connect(self.db_path)
        for key, value in values.items():
            connection.execute("UPDATE settings SET value = ? WHERE key = ?", (value, key))
        connection.execute("INSERT INTO notes (title, content, created_at, updated_at) VALUES ('Keep me', 'data', '2026-01-01', '2026-01-01')")
        connection.commit()
        connection.close()

    def rows(self):
        connection = sqlite3.connect(self.db_path)
        try:
            return dict(connection.execute("SELECT key, value FROM settings").fetchall())
        finally:
            connection.close()

    def test_old_minicpm_setup_keeps_working_and_nothing_is_lost(self):
        self.legacy_install({"default_model": "openbmb/minicpm5-2b:latest",
                             "ocr_model": "openbmb/minicpm-ocr1.0", "vision_model": "openbmb/minicpm-v4.6",
                             "temperature": "0.3"})
        app = create_app({"TESTING": True, "DATABASE": self.db_path})
        rows = self.rows()
        self.assertEqual(rows["default_model"], "openbmb/minicpm5-2b:latest")
        self.assertEqual(rows["ocr_model"], "openbmb/minicpm-ocr1.0")
        self.assertEqual(rows["vision_model"], "openbmb/minicpm-v4.6")
        self.assertEqual(rows["temperature"], "0.3")
        connection = sqlite3.connect(self.db_path)
        self.assertEqual(connection.execute("SELECT COUNT(*) FROM notes").fetchone()[0], 1)
        connection.close()
        with mock.patch.object(ollama, "list_models", return_value=[]), \
             mock.patch.object(ollama, "model_capabilities", return_value=None):
            page = app.test_client().get("/settings").get_data(as_text=True)
        self.assertIn("Separate models from an earlier setup", page)
        self.assertIn("OCR: openbmb/minicpm-ocr1.0", page)
        self.assertIn("Vision: openbmb/minicpm-v4.6", page)

    def test_override_equal_to_ai_model_is_folded_in(self):
        self.legacy_install({"default_model": "qwen2.5vl:3b", "ocr_model": "qwen2.5vl:3b:latest",
                             "vision_model": "qwen2.5vl:3b"})
        create_app({"TESTING": True, "DATABASE": self.db_path})
        rows = self.rows()
        self.assertEqual(rows["default_model"], "qwen2.5vl:3b")
        self.assertEqual(rows["vision_model"], "")
        self.assertEqual(rows["ocr_model"], "")  # invalid leftover cleared

    def test_user_can_switch_overrides_to_the_ai_model(self):
        self.legacy_install({"ocr_model": "openbmb/minicpm-ocr1.0", "vision_model": "openbmb/minicpm-v4.6"})
        app = create_app({"TESTING": True, "DATABASE": self.db_path})
        with mock.patch.object(ollama, "unload_model", return_value=True):
            response = app.test_client().post("/settings", data={"clear_ocr_model": "1", "clear_vision_model": "1"},
                                              headers={"Accept": "application/json"})
        self.assertTrue(response.get_json()["ok"])
        rows = self.rows()
        self.assertEqual((rows["ocr_model"], rows["vision_model"]), ("", ""))

    def test_form_without_clear_keeps_overrides(self):
        self.legacy_install({"ocr_model": "openbmb/minicpm-ocr1.0"})
        app = create_app({"TESTING": True, "DATABASE": self.db_path})
        with mock.patch.object(ollama, "unload_model", return_value=True):
            app.test_client().post("/settings", data={"operator_name": "Op", "ocr_model": "evil/model"},
                                   headers={"Accept": "application/json"})
        self.assertEqual(self.rows()["ocr_model"], "openbmb/minicpm-ocr1.0")

    def test_reset_restores_qwen_default_without_downloading(self):
        self.legacy_install({"default_model": "gemma3:1b"})
        app = create_app({"TESTING": True, "DATABASE": self.db_path})
        with mock.patch.object(ollama, "pull_model") as pull:
            app.test_client().post("/settings/reset", json={})
        pull.assert_not_called()
        self.assertEqual(self.rows()["default_model"], "qwen3.5:2b")
        self.assertEqual(self.rows()["ocr_model"], "")


class ErrorTests(AppCase):
    def test_text_only_ai_model_gives_a_clear_vision_and_ocr_error(self):
        self.capabilities = TEXT_ONLY
        response = self.client.post("/api/vision/ask", data={"image": (io.BytesIO(PNG), "p.png")},
                                    content_type="multipart/form-data")
        self.assertEqual(response.status_code, 400)
        self.assertIn("can't read images", response.get_json()["error"])
        _, response = self.ocr_model_used()
        self.assertEqual(response.status_code, 503)
        self.assertIn("can't read images", response.get_json()["error"])
        self.assertIn("can&#39;t read images", self.client.get("/vision").get_data(as_text=True))

    def test_missing_model_message_points_to_settings(self):
        message = ollama._friendly_error("model 'qwen3.5:4b' not found", "qwen3.5:4b")
        self.assertIn("isn't installed", message)
        self.assertIn("Settings → AI model", message)
        self.assertIn("ollama pull qwen3.5:4b", message)

    def test_memory_errors_suggest_a_smaller_model(self):
        message = ollama._friendly_error(
            "model requires more system memory (9.1 GiB) than is available (5.2 GiB)", "qwen3.5:9b")
        self.assertIn("Qwen3.5 2B", message)
        self.assertIn("context size", message)
        streamed = [b'{"error":"CUDA error: out of memory"}\n']

        class Stream(list):
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        with mock.patch.object(ollama, "_open_chat_with_think_fallback", return_value=Stream(streamed)):
            with self.assertRaises(ollama.OllamaError) as caught:
                list(ollama.describe_image("http://x", "qwen3.5:9b", PNG, "Hi"))
        self.assertIn("smaller AI model", str(caught.exception))


class InstallTests(AppCase):
    installed = ["qwen3.5:2b", "qwen3.5:4b"]

    def test_pull_allows_any_tier_and_rejects_other_models(self):
        with mock.patch.object(ollama, "pull_model", lambda url, model: iter([{"status": "success"}])):
            for entry in AI_MODEL_LINEUP:
                response = self.client.post("/api/ollama/pull", json={"model": entry["id"]})
                self.assertEqual(response.status_code, 200)
                self.assertIn("event: done", response.get_data(as_text=True))
            self.assertEqual(self.client.post("/api/ollama/pull", json={"model": "random/model"}).status_code, 400)

    def test_status_reports_lineup_install_state(self):
        status = self.client.get("/api/ollama/status").get_json()
        self.assertEqual({row["id"]: row["installed"] for row in status["lineup"]},
                         {"qwen3.5:2b": True, "qwen3.5:4b": True, "qwen3.5:9b": False})
        self.assertEqual(status["ai_options"][0]["id"], "qwen3.5:2b")

    def test_remove_refuses_the_selected_model(self):
        with mock.patch.object(ollama, "delete_model") as delete:
            refused = self.client.post("/api/ollama/remove", json={"model": "qwen3.5:2b"})
            removed = self.client.post("/api/ollama/remove", json={"model": "qwen3.5:4b"})
            other = self.client.post("/api/ollama/remove", json={"model": "llama3.2"})
        self.assertEqual(refused.status_code, 400)
        self.assertEqual(removed.status_code, 200)
        self.assertEqual(other.status_code, 400)
        delete.assert_called_once()
        self.assertEqual(delete.call_args.args[1], "qwen3.5:4b")


class ResourceTests(unittest.TestCase):
    def test_only_one_image_request_runs_at_a_time(self):
        started = threading.Event()
        release = threading.Event()

        def hold():
            with ollama.image_slot():
                started.set()
                release.wait(5)

        worker = threading.Thread(target=hold)
        worker.start()
        started.wait(5)
        with self.assertRaises(ollama.OllamaError):
            with ollama.image_slot(wait=0.05):
                pass
        release.set()
        worker.join()
        with ollama.image_slot(wait=0.5):
            pass

    def test_large_images_are_downscaled_small_ones_untouched(self):
        small = _png(800, 600)
        self.assertEqual(image_prep.prepare_image(small, "image/png"), (small, "image/png"))
        import pymupdf
        big, mime = image_prep.prepare_image(_png(4000, 3000), "image/png")
        pixmap = pymupdf.Pixmap(big)
        self.assertEqual(max(pixmap.width, pixmap.height), image_prep.MAX_IMAGE_SIDE)
        self.assertAlmostEqual(pixmap.width / pixmap.height, 4 / 3, places=2)
        jpeg, mime = image_prep.prepare_image(_png(3000, 4000), "image/jpeg")
        self.assertEqual(mime, "image/jpeg")
        self.assertEqual(image_prep.prepare_image(b"not an image", "image/png"), (b"not an image", "image/png"))

    def test_capabilities_are_cached_per_model(self):
        ollama.clear_capability_cache()
        calls = []

        class Response:
            def read(self):
                return b'{"capabilities":["completion","vision"]}'

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        def fake(request, timeout=None):
            calls.append(request.full_url)
            return Response()

        with mock.patch.object(ollama.urlrequest, "urlopen", fake):
            self.assertTrue(ollama.supports_images("http://x", "qwen3.5:2b"))
            self.assertTrue(ollama.supports_images("http://x", "qwen3.5:2b"))
            self.assertFalse(ollama.supports_thinking("http://x", "qwen3.5:2b"))
        self.assertEqual(len(calls), 1)
        ollama.clear_capability_cache()


if __name__ == "__main__":
    unittest.main()
