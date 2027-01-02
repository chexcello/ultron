"""Main AI model (qwen3.5) and dedicated OCR model (openbmb/minicpm-ocr1.0)."""

import io
import os
import sqlite3
import tempfile
import threading
import unittest
from unittest import mock

from ultron import create_app
from ultron.blueprints import chat as chat_blueprint
from ultron.constants import AI_MODEL_LINEUP, DEFAULT_MODEL, DEFAULT_SETTINGS, OCR_MODEL, OCR_MODEL_ID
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
        self.assertEqual([m["id"] for m in AI_MODEL_LINEUP], [m["id"].lower() for m in AI_MODEL_LINEUP])

    def test_dedicated_ocr_model_is_its_own_default(self):
        self.assertEqual(OCR_MODEL_ID, "openbmb/minicpm-ocr1.0")
        self.assertEqual(OCR_MODEL["id"], "openbmb/minicpm-ocr1.0")
        self.assertEqual(DEFAULT_SETTINGS["ocr_model"], "openbmb/minicpm-ocr1.0")
        self.assertEqual(DEFAULT_SETTINGS["vision_model"], "")

    def test_tasks_resolve_to_main_model_and_dedicated_ocr(self):
        settings = {"default_model": "qwen3.5:4b", "ocr_model": "openbmb/minicpm-ocr1.0", "vision_model": ""}
        for task in ("chat", "vision"):
            self.assertEqual(ai_models.task_model(settings, task), "qwen3.5:4b")
            self.assertEqual(ai_models.keep_alive(settings, task), ollama.DEFAULT_KEEP_ALIVE)
        self.assertEqual(ai_models.task_model(settings, "ocr"), "openbmb/minicpm-ocr1.0")
        self.assertEqual(ai_models.keep_alive(settings, "ocr"), ollama.OCR_KEEP_ALIVE)
        # OCR is reused for a short time so repeated OCR requests do not reload it.
        self.assertEqual(ollama.OCR_KEEP_ALIVE, "5m")
        # Only OCR (not the main model) can be released by Audio or Image Gen.
        self.assertEqual(ai_models.specialist_models(settings), ("openbmb/minicpm-ocr1.0",))

    def test_ocr_keeps_explicit_saved_model_and_is_independent_of_main(self):
        settings = {"default_model": "qwen3.5:9b", "ocr_model": "custom/ocr:latest", "vision_model": "x"}
        self.assertEqual(ai_models.task_model(settings, "ocr"), "custom/ocr:latest")
        self.assertEqual(ai_models.task_model(settings, "vision"), "qwen3.5:9b")
        self.assertEqual(ai_models.task_model({"ocr_model": ""}, "ocr"), OCR_MODEL_ID)
        self.assertEqual(ai_models.task_model({}, "ocr"), OCR_MODEL_ID)

    def test_selector_lists_tiers_then_other_installed_then_saved(self):
        options = ai_models.selector_options(["qwen3.5:2b", "llama3.2:latest"], "custom/model")
        self.assertEqual([o["id"] for o in options],
                         ["qwen3.5:2b", "qwen3.5:4b", "qwen3.5:9b", "llama3.2:latest", "custom/model"])
        self.assertEqual(options[0]["label"], "qwen3.5:2b")
        self.assertIn("Recommended for everyday computers", options[0]["note"])
        self.assertTrue(options[0]["installed"])
        self.assertIn("Not installed", options[1]["note"])
        self.assertEqual(options[1]["label"], "qwen3.5:4b")
        self.assertEqual(options[3]["note"], "Installed")
        self.assertNotIn("other model", options[3]["note"])
        self.assertTrue(options[-1]["selected"])

    def test_ocr_status_reports_exact_id_and_install_state(self):
        missing = ai_models.ocr_status([])
        self.assertEqual(missing["id"], "openbmb/minicpm-ocr1.0")
        self.assertFalse(missing["installed"])
        present = ai_models.ocr_status(["openbmb/minicpm-ocr1.0"])
        self.assertTrue(present["installed"])

    def test_image_problem_only_when_ollama_says_no_vision(self):
        with mock.patch.object(ollama, "model_capabilities", return_value=TEXT_ONLY):
            self.assertIn("can't read images", ai_models.image_model_problem("http://x", "gemma3:1b"))
            self.assertIn("can't read images", ai_models.ocr_model_problem("http://x", "openbmb/minicpm-ocr1.0"))
        with mock.patch.object(ollama, "model_capabilities", return_value=VISION):
            self.assertIsNone(ai_models.image_model_problem("http://x", "qwen3.5:2b"))
            self.assertIsNone(ai_models.ocr_model_problem("http://x", "openbmb/minicpm-ocr1.0"))
        with mock.patch.object(ollama, "model_capabilities", return_value=None):
            self.assertIsNone(ai_models.image_model_problem("http://x", "qwen3.5:2b"))
            self.assertIsNone(ai_models.ocr_model_problem("http://x", "openbmb/minicpm-ocr1.0"))

    def test_full_model_name_adds_latest_only_without_tag(self):
        self.assertEqual(ollama.full_model_name("custom/model"), "custom/model:latest")
        self.assertEqual(ollama.full_model_name("qwen3.5:2b"), "qwen3.5:2b")
        self.assertEqual(ollama.full_model_name("openbmb/minicpm-ocr1.0"), "openbmb/minicpm-ocr1.0:latest")
        self.assertEqual(ollama.full_model_name("openbmb/minicpm-ocr1.0:latest"), "openbmb/minicpm-ocr1.0:latest")


class FreshInstallTests(AppCase):
    def test_fresh_install_uses_qwen35_2b_and_minicpm_ocr(self):
        settings = self.settings()
        self.assertEqual(settings["default_model"], "qwen3.5:2b")
        self.assertEqual(settings["ocr_model"], "openbmb/minicpm-ocr1.0")
        self.assertEqual(self.vision_model_used()[0]["model"], "qwen3.5:2b")
        seen, response = self.ocr_model_used()
        self.assertEqual(response.status_code, 201, response.get_data(as_text=True))
        self.assertEqual(seen["model"], "openbmb/minicpm-ocr1.0")
        self.assertEqual(self.chat_model_used()[0]["model"], "qwen3.5:2b")

    def test_settings_page_has_one_main_picker_and_dedicated_ocr(self):
        page = self.client.get("/settings").get_data(as_text=True)
        self.assertIn('id="default_model"', page)
        self.assertNotIn('id="ocr_model"', page)
        self.assertNotIn('id="vision_model"', page)
        self.assertIn('<option value="qwen3.5:2b" selected>', page)
        self.assertIn("Recommended for everyday computers", page)
        self.assertIn("Recommended for stronger hardware", page)
        self.assertIn("Recommended for high-end hardware", page)
        for entry in AI_MODEL_LINEUP:
            self.assertIn(f'data-ai-model="{entry["id"]}" data-state="not_installed"', page)
            self.assertIn(entry["memory"], page)
        self.assertIn('data-ocr-model="openbmb/minicpm-ocr1.0"', page)
        self.assertIn("Dedicated OCR model", page)
        self.assertIn(OCR_MODEL["purpose"], page)
        self.assertIn(OCR_MODEL["download"], page)
        self.assertIn("isn't installed yet", page)
        self.assertNotIn("Separate models from an earlier setup", page)
        # Displayed model identifiers stay exact and lowercase.
        for stale in ("Qwen3.5 2B", "Qwen 3.5 2B", "GLM-OCR", "GLM OCR Q8_0"):
            self.assertNotIn(stale, page)

    def test_uninstalled_saved_model_is_never_replaced(self):
        self.installed = ["llama3.2:latest"]
        for path in ("/", "/chat", "/settings", "/research"):
            self.assertEqual(self.client.get(path).status_code, 200, path)
        self.assertEqual(self.settings()["default_model"], "qwen3.5:2b")

    def test_uninstalled_model_cannot_be_selected(self):
        response = self.save(default_model="qwen3.5:4b")
        self.assertEqual(response.status_code, 400)
        self.assertIn("isn't installed", response.get_json()["error"])
        self.assertEqual(self.settings()["default_model"], "qwen3.5:2b")

    def test_nothing_downloads_without_a_click(self):
        with mock.patch.object(ollama, "pull_model") as pull:
            self.client.get("/settings")
            self.client.get("/")
            self.save(default_model="qwen3.5:9b")
        pull.assert_not_called()


class SwitchingTests(AppCase):
    installed = ["qwen3.5:2b", "qwen3.5:4b", "qwen3.5:9b", "openbmb/minicpm-ocr1.0"]

    def test_switching_updates_chat_and_vision_but_ocr_stays_dedicated(self):
        self.chat_model_used()  # a conversation started on qwen3.5:2b
        for model in ("qwen3.5:4b", "qwen3.5:9b"):
            self.assertTrue(self.save(default_model=model).get_json()["ok"])
            self.restart()
            self.assertEqual(self.settings()["default_model"], model)
            self.assertEqual(self.settings()["ocr_model"], "openbmb/minicpm-ocr1.0")
            self.assertEqual(self.vision_model_used()[0]["model"], model)
            self.assertEqual(self.ocr_model_used()[0]["model"], "openbmb/minicpm-ocr1.0")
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

    def test_chat_vision_and_ocr_use_expected_keep_alive_and_context(self):
        self.save(num_ctx="16384")
        vision, _ = self.vision_model_used()
        ocr, _ = self.ocr_model_used()
        chat, _ = self.chat_model_used()
        self.assertEqual(vision["keep_alive"], ollama.DEFAULT_KEEP_ALIVE)
        self.assertEqual(ocr["keep_alive"], ollama.OCR_KEEP_ALIVE)
        self.assertEqual(int(vision["num_ctx"]), int(ocr["num_ctx"]))
        self.assertEqual(int(chat["num_ctx"]), int(vision["num_ctx"]))

    def test_ocr_warmup_uses_the_dedicated_model_and_context(self):
        with mock.patch.object(ollama, "preload_model") as preload:
            response = self.client.post("/api/documents/ocr/warm")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["model"], "openbmb/minicpm-ocr1.0")
        preload.assert_called_once()
        self.assertEqual(preload.call_args.args[1], "openbmb/minicpm-ocr1.0")
        self.assertEqual(preload.call_args.kwargs["num_ctx"], "16384")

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

    def test_old_minicpm_setup_keeps_data_and_migrates_ocr(self):
        self.legacy_install({"default_model": "openbmb/minicpm5-2b:latest",
                             "ocr_model": "openbmb/minicpm-ocr1.0", "vision_model": "openbmb/minicpm-v4.6",
                             "temperature": "0.3"})
        app = create_app({"TESTING": True, "DATABASE": self.db_path})
        rows = self.rows()
        # Old main model and user preferences stay; OCR moves to openbmb/minicpm-ocr1.0;
        # the old separate vision setting is cleared because Vision uses the main model.
        self.assertEqual(rows["default_model"], "openbmb/minicpm5-2b:latest")
        self.assertEqual(rows["ocr_model"], "openbmb/minicpm-ocr1.0")
        self.assertEqual(rows["vision_model"], "")
        self.assertEqual(rows["temperature"], "0.3")
        connection = sqlite3.connect(self.db_path)
        self.assertEqual(connection.execute("SELECT COUNT(*) FROM notes").fetchone()[0], 1)
        connection.close()
        with mock.patch.object(ollama, "list_models", return_value=[]), \
             mock.patch.object(ollama, "model_capabilities", return_value=None):
            page = app.test_client().get("/settings").get_data(as_text=True)
        self.assertNotIn("Separate models from an earlier setup", page)
        self.assertIn('data-ocr-model="openbmb/minicpm-ocr1.0"', page)
        self.assertIn("openbmb/minicpm5-2b:latest", page)

    def test_explicit_ocr_preference_is_preserved_without_download(self):
        self.legacy_install({"default_model": "qwen2.5vl:3b", "ocr_model": "qwen2.5vl:3b:latest",
                             "vision_model": "qwen2.5vl:3b"})
        with mock.patch.object(ollama, "pull_model") as pull:
            create_app({"TESTING": True, "DATABASE": self.db_path})
        pull.assert_not_called()
        rows = self.rows()
        self.assertEqual(rows["default_model"], "qwen2.5vl:3b")
        self.assertEqual(rows["vision_model"], "")
        # An explicitly saved OCR model is not overwritten by the new default.
        self.assertEqual(rows["ocr_model"], "qwen2.5vl:3b:latest")

    def test_previous_fixed_ocr_default_migrates_to_new_default(self):
        self.legacy_install({"ocr_model": "glm-ocr:q8_0"})
        create_app({"TESTING": True, "DATABASE": self.db_path})
        self.assertEqual(self.rows()["ocr_model"], "openbmb/minicpm-ocr1.0")

    def test_saving_settings_preserves_explicit_ocr_preference(self):
        self.legacy_install({"ocr_model": "custom/ocr:latest"})
        app = create_app({"TESTING": True, "DATABASE": self.db_path})
        with mock.patch.object(ollama, "unload_model", return_value=True):
            response = app.test_client().post("/settings", data={"operator_name": "Op"},
                                              headers={"Accept": "application/json"})
        self.assertTrue(response.get_json()["ok"])
        self.assertEqual(self.rows()["ocr_model"], "custom/ocr:latest")

    def test_saving_settings_keeps_dedicated_ocr_model(self):
        self.legacy_install({"ocr_model": "openbmb/minicpm-ocr1.0", "vision_model": "openbmb/minicpm-v4.6"})
        app = create_app({"TESTING": True, "DATABASE": self.db_path})
        with mock.patch.object(ollama, "unload_model", return_value=True):
            response = app.test_client().post("/settings", data={"operator_name": "Op"},
                                              headers={"Accept": "application/json"})
        self.assertTrue(response.get_json()["ok"])
        rows = self.rows()
        self.assertEqual(rows["ocr_model"], "openbmb/minicpm-ocr1.0")
        self.assertEqual(rows["vision_model"], "")

    def test_form_ignores_old_ocr_and_vision_fields(self):
        self.legacy_install({"ocr_model": "openbmb/minicpm-ocr1.0"})
        app = create_app({"TESTING": True, "DATABASE": self.db_path})
        with mock.patch.object(ollama, "unload_model", return_value=True):
            app.test_client().post("/settings", data={"operator_name": "Op", "ocr_model": "evil/model",
                                                      "vision_model": "evil/model"},
                                   headers={"Accept": "application/json"})
        rows = self.rows()
        self.assertEqual(rows["ocr_model"], "openbmb/minicpm-ocr1.0")
        self.assertEqual(rows["vision_model"], "")

    def test_reset_restores_defaults_without_downloading(self):
        self.legacy_install({"default_model": "gemma3:1b", "ocr_model": "openbmb/minicpm-ocr1.0"})
        app = create_app({"TESTING": True, "DATABASE": self.db_path})
        with mock.patch.object(ollama, "pull_model") as pull:
            app.test_client().post("/settings/reset", json={})
        pull.assert_not_called()
        rows = self.rows()
        self.assertEqual(rows["default_model"], "qwen3.5:2b")
        self.assertEqual(rows["ocr_model"], "openbmb/minicpm-ocr1.0")
        self.assertEqual(rows["vision_model"], "")


class ErrorTests(AppCase):
    def test_text_only_main_model_fails_vision_but_ocr_stays_independent(self):
        def capabilities(base_url, model, timeout=1.5):
            return VISION if ollama.same_model(model, "openbmb/minicpm-ocr1.0") else TEXT_ONLY

        with mock.patch.object(ollama, "model_capabilities", side_effect=capabilities):
            response = self.client.post("/api/vision/ask", data={"image": (io.BytesIO(PNG), "p.png")},
                                        content_type="multipart/form-data")
            self.assertEqual(response.status_code, 400)
            self.assertIn("can't read images", response.get_json()["error"])
            seen, response = self.ocr_model_used()
            self.assertEqual(response.status_code, 201, response.get_data(as_text=True))
            self.assertEqual(seen["model"], "openbmb/minicpm-ocr1.0")
            self.assertIn("can&#39;t read images", self.client.get("/vision").get_data(as_text=True))

    def test_ocr_model_that_cannot_read_images_gives_clear_error(self):
        def capabilities(base_url, model, timeout=1.5):
            return TEXT_ONLY if ollama.same_model(model, "openbmb/minicpm-ocr1.0") else VISION

        with mock.patch.object(ollama, "model_capabilities", side_effect=capabilities):
            _, response = self.ocr_model_used()
        self.assertEqual(response.status_code, 503)
        self.assertIn("can't read images", response.get_json()["error"])

    def test_missing_model_message_points_to_the_right_settings_section(self):
        message = ollama._friendly_error("model 'qwen3.5:4b' not found", "qwen3.5:4b")
        self.assertIn("isn't installed", message)
        self.assertIn("Settings → AI model", message)
        self.assertIn("ollama pull qwen3.5:4b", message)
        ocr_message = ollama._friendly_error("model 'openbmb/minicpm-ocr1.0' not found", "openbmb/minicpm-ocr1.0")
        self.assertIn("Settings → OCR model", ocr_message)
        self.assertIn("ollama pull openbmb/minicpm-ocr1.0", ocr_message)

    def test_memory_errors_suggest_the_smaller_default_model(self):
        message = ollama._friendly_error(
            "model requires more system memory (9.1 GiB) than is available (5.2 GiB)", "qwen3.5:9b")
        self.assertIn("qwen3.5:2b", message)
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
        self.assertIn("smaller main AI model", str(caught.exception))


class InstallTests(AppCase):
    installed = ["qwen3.5:2b", "qwen3.5:4b"]

    def test_pull_allows_tiers_and_ocr_model_and_rejects_other_models(self):
        with mock.patch.object(ollama, "pull_model", lambda url, model: iter([{"status": "success"}])):
            for model in [entry["id"] for entry in AI_MODEL_LINEUP] + ["openbmb/minicpm-ocr1.0"]:
                response = self.client.post("/api/ollama/pull", json={"model": model})
                self.assertEqual(response.status_code, 200, model)
                self.assertIn("event: done", response.get_data(as_text=True))
            self.assertEqual(self.client.post("/api/ollama/pull", json={"model": "random/model"}).status_code, 400)

    def test_status_reports_lineup_and_ocr_install_state(self):
        status = self.client.get("/api/ollama/status").get_json()
        self.assertEqual({row["id"]: row["installed"] for row in status["lineup"]},
                         {"qwen3.5:2b": True, "qwen3.5:4b": True, "qwen3.5:9b": False})
        self.assertEqual(status["ai_options"][0]["id"], "qwen3.5:2b")
        self.assertEqual(status["ocr"]["id"], "openbmb/minicpm-ocr1.0")
        self.assertFalse(status["ocr"]["installed"])

        self.installed = ["qwen3.5:2b", "openbmb/minicpm-ocr1.0"]
        status = self.client.get("/api/ollama/status").get_json()
        self.assertTrue(status["ocr"]["installed"])

    def test_remove_refuses_selected_main_model_and_allows_ocr(self):
        with mock.patch.object(ollama, "delete_model") as delete:
            refused = self.client.post("/api/ollama/remove", json={"model": "qwen3.5:2b"})
            removed = self.client.post("/api/ollama/remove", json={"model": "qwen3.5:4b"})
            other = self.client.post("/api/ollama/remove", json={"model": "llama3.2"})
            ocr_removed = self.client.post("/api/ollama/remove", json={"model": "openbmb/minicpm-ocr1.0"})
        self.assertEqual(refused.status_code, 400)
        self.assertEqual(removed.status_code, 200)
        self.assertEqual(other.status_code, 400)
        self.assertEqual(ocr_removed.status_code, 200)
        removed_models = [call.args[1] for call in delete.call_args_list]
        self.assertEqual(removed_models, ["qwen3.5:4b", "openbmb/minicpm-ocr1.0"])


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
