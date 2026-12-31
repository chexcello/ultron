import json
import os
import tempfile
import threading
import time
import unittest
from unittest import mock

from ultron import create_app
from ultron.services import imagegen, model_store
from tests import fakes


def install_model(root, model_id):
    meta = imagegen.IMAGE_MODELS[model_id]
    os.makedirs(root, exist_ok=True)
    path = imagegen.model_path(root, model_id)
    with open(path, "wb") as handle:
        handle.truncate(meta["size"])
    with open(path + model_store.MARKER_SUFFIX, "w") as handle:
        json.dump({"sha256": meta["sha256"], "size": meta["size"]}, handle)


class ImageTestCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.root = os.path.join(folder.name, "image-models")
        self.out = os.path.join(folder.name, "images")
        self.bin = os.path.join(folder.name, "bin")
        os.makedirs(self.bin)
        self.sd = fakes.write_script(self.bin, "sd-cli", fakes.FAKE_SD)
        self.args_log = os.path.join(folder.name, "sd-args.log")
        env = mock.patch.dict(os.environ, {"ULTRON_SD_CLI": self.sd, "FAKE_SD_LOG": self.args_log,
                                           "FAKE_SD_MODE": "ok"})
        env.start()
        self.addCleanup(env.stop)
        self.app = create_app({"TESTING": True, "DATABASE": os.path.join(folder.name, "test.db"),
                               "AUDIO_MODELS_DIR": os.path.join(folder.name, "audio-models"),
                               "IMAGE_MODELS_DIR": self.root, "GENERATED_IMAGES_DIR": self.out,
                               "ENGINES_DIR": os.path.join(folder.name, "engines")})
        self.client = self.app.test_client()
        imagegen.downloads = model_store.ModelStore(imagegen.IMAGE_MODELS, error_cls=imagegen.ImageGenError,
                                                    kind="image model")
        imagegen.runtime = imagegen.SdRuntime()
        patcher = mock.patch("ultron.blueprints.imagegen.unload_ollama_specialists", return_value=[])
        self.unload = patcher.start()
        self.addCleanup(patcher.stop)

    def generate(self, **body):
        body.setdefault("prompt", "a red fox in the snow")
        response = self.client.post("/api/image/generate", json=body)
        return response, response.get_data(as_text=True)

    def last_args(self):
        with open(self.args_log) as handle:
            return json.loads(handle.read().splitlines()[-1])

    @staticmethod
    def events(body):
        out = []
        for block in body.strip().split("\n\n"):
            lines = block.split("\n")
            out.append((lines[0][7:], json.loads(lines[1][6:])))
        return out


class ImageModelTests(ImageTestCase):
    def test_catalog_and_engine_status(self):
        status = self.client.get("/api/image/models").get_json()
        self.assertEqual(status["engine"], "stable-diffusion.cpp")
        self.assertTrue(status["engine_available"])
        self.assertEqual(status["selected"], "sdxs-512")
        self.assertEqual([row["id"] for row in status["models"]], ["sdxs-512", "sd-turbo", "sd15-q4_0"])
        sdxs = status["models"][0]
        self.assertEqual(sdxs["defaults"]["steps"], 1)
        self.assertEqual(sdxs["state"], "not_installed")
        for meta in imagegen.IMAGE_MODELS.values():
            self.assertTrue(meta["file"].endswith(".gguf"))
            self.assertEqual(len(meta["sha256"]), 64)

    def test_engine_missing(self):
        with mock.patch.dict(os.environ, {"ULTRON_SD_CLI": os.path.join(self.bin, "missing")}):
            status = self.client.get("/api/image/models").get_json()
            self.assertFalse(status["engine_available"])
            self.assertIn("stable-diffusion.cpp is not installed", status["engine_error"])
            install_model(self.root, "sdxs-512")
            response, _ = self.generate()
            self.assertEqual(response.status_code, 400)
            self.assertIn("install-engines.sh", response.get_json()["error"])

    def test_install_and_uninstall_with_verified_download(self):
        data = os.urandom(512 * 1024)
        catalog = {"tiny": dict(fakes.fake_catalog_entry(data, file="tiny.gguf"),
                                defaults={"width": 512, "height": 512, "steps": 1, "cfg_scale": 1.0,
                                          "sampler": "euler_a"}, negative_prompt=False)}
        with mock.patch.dict(imagegen.IMAGE_MODELS, catalog, clear=True), \
                mock.patch.object(model_store.ModelStore, "_open",
                                  lambda store, url, offset: fakes.FakeResponse(data)):
            self.assertEqual(self.client.post("/api/image/models/tiny/install").status_code, 200)
            imagegen.downloads.wait("tiny", 5)
            self.assertTrue(imagegen.is_installed(self.root, "tiny"))
            self.assertEqual(self.client.post("/api/image/models/tiny/uninstall").status_code, 200)
            self.assertFalse(os.path.exists(imagegen.model_path(self.root, "tiny")))

    def test_cancel_download(self):
        data = os.urandom(3 * 1024 * 1024)
        gate = threading.Event()
        catalog = {"tiny": dict(fakes.fake_catalog_entry(data, file="tiny.gguf"),
                                defaults={}, negative_prompt=False)}
        with mock.patch.dict(imagegen.IMAGE_MODELS, catalog, clear=True), \
                mock.patch.object(model_store.ModelStore, "_open",
                                  lambda store, url, offset: fakes.FakeResponse(data, chunk_hook=lambda b: gate.wait(5))):
            self.client.post("/api/image/models/tiny/install")
            self.assertEqual(self.client.post("/api/image/models/tiny/cancel").status_code, 200)
            gate.set()
            imagegen.downloads.wait("tiny", 5)
            self.assertEqual(imagegen.downloads.get("tiny")["status"], "cancelled")
            self.assertFalse(os.path.exists(imagegen.downloads.partial_path(self.root, "tiny")))

    def test_unknown_models_rejected(self):
        for action in ("install", "cancel", "uninstall"):
            self.assertEqual(self.client.post(f"/api/image/models/nope/{action}").status_code, 400)

    def test_pages_render_and_settings_save(self):
        page = self.client.get("/image").get_data(as_text=True)
        self.assertIn("stable-diffusion.cpp", page)
        self.assertIn("No image models installed", page)
        settings = self.client.get("/settings").get_data(as_text=True)
        self.assertIn("Image generation", settings)
        self.assertIn('data-image-model="sdxs-512"', settings)
        self.client.post("/settings", data={"image_model": "sd15-q4_0"}, headers={"Accept": "application/json"})
        self.assertEqual(self.client.get("/api/image/models").get_json()["selected"], "sd15-q4_0")
        self.client.post("/settings", data={"image_model": "bogus"}, headers={"Accept": "application/json"})
        self.assertEqual(self.client.get("/api/image/models").get_json()["selected"], "sdxs-512")
        nav = self.client.get("/").get_data(as_text=True)
        self.assertIn('href="/image"', nav)


class GenerationTests(ImageTestCase):
    def setUp(self):
        super().setUp()
        install_model(self.root, "sdxs-512")
        install_model(self.root, "sd15-q4_0")

    def test_generates_saves_and_lists_image(self):
        response, body = self.generate(seed=42)
        self.assertEqual(response.status_code, 200)
        events = self.events(body)
        names = [name for name, _ in events]
        self.assertEqual(names[0], "meta")
        self.assertEqual(names[-1], "done")
        progress = [data for name, data in events if name == "progress" and data["stage"] == "sampling"]
        self.assertEqual(progress[-1], {"stage": "sampling", "step": 1, "total": 1})
        image = events[-1][1]["image"]
        self.assertEqual(image["seed"], 42)
        self.assertEqual(image["model"], "sdxs-512")
        args = self.last_args()
        self.assertEqual(args[args.index("--steps") + 1], "1")
        self.assertEqual(args[args.index("--cfg-scale") + 1], "1")
        self.assertEqual(args[args.index("--seed") + 1], "42")
        self.assertNotIn("-n", args)  # no negative prompt without guidance
        self.assertNotIn("--vae-tiling", args)
        self.unload.assert_called_once()
        png = self.client.get(image["url"])
        self.assertEqual(png.status_code, 200)
        self.assertTrue(png.data.startswith(b"\x89PNG"))
        listed = self.client.get("/api/image/gallery").get_json()["images"]
        self.assertEqual([item["id"] for item in listed], [image["id"]])
        self.assertEqual(listed[0]["prompt"], "a red fox in the snow")
        self.assertFalse(imagegen.runtime.busy)

    def test_step_progress_and_options_for_guided_model(self):
        _, body = self.generate(model="sd15-q4_0", steps=4, cfg_scale=7, negative_prompt="blurry",
                                width=384, height=640, low_memory=True, sampler="dpm++2m")
        steps = [data["step"] for name, data in self.events(body) if name == "progress" and data["stage"] == "sampling"]
        self.assertEqual(steps, [1, 2, 3, 4])
        args = self.last_args()
        self.assertEqual(args[args.index("-n") + 1], "blurry")
        self.assertEqual(args[args.index("-W") + 1], "384")
        self.assertEqual(args[args.index("-H") + 1], "640")
        self.assertEqual(args[args.index("--sampling-method") + 1], "dpm++2m")
        self.assertIn("--vae-tiling", args)

    def test_random_seed_is_recorded(self):
        _, body = self.generate(seed=-1)
        image = self.events(body)[-1][1]["image"]
        self.assertGreaterEqual(image["seed"], 0)
        args = self.last_args()
        self.assertEqual(args[args.index("--seed") + 1], str(image["seed"]))

    def test_validation_errors(self):
        cases = [({"prompt": ""}, "Describe the image"), ({"width": 500}, "Width and height"),
                 ({"steps": 0}, "Steps"), ({"steps": 99}, "Steps"), ({"cfg_scale": 50}, "Guidance"),
                 ({"sampler": "x"}, "sampler"), ({"seed": "abc"}, "Seed"), ({"model": "nope"}, "Unknown"),
                 ({"model": "sd-turbo"}, "not installed"), ({"prompt": "x" * 5000}, "too long")]
        for body, text in cases:
            payload = {"prompt": "fox", **body}
            response = self.client.post("/api/image/generate", json=payload)
            self.assertEqual(response.status_code, 400, body)
            self.assertIn(text, response.get_json()["error"], body)

    def test_engine_errors_are_readable(self):
        with mock.patch.dict(os.environ, {"FAKE_SD_MODE": "oom"}):
            self.assertIn("Not enough memory", self.generate()[1])
        with mock.patch.dict(os.environ, {"FAKE_SD_MODE": "fail"}):
            self.assertIn("could not load this model", self.generate()[1])
        with mock.patch.dict(os.environ, {"FAKE_SD_MODE": "noimage"}):
            self.assertIn("without writing an image", self.generate()[1])
        self.assertEqual(self.client.get("/api/image/gallery").get_json()["images"], [])
        self.assertFalse(imagegen.runtime.busy)

    def test_cancel_stops_generation_and_cleans_up(self):
        result = {}
        before = set(os.listdir(tempfile.gettempdir()))
        with mock.patch.dict(os.environ, {"FAKE_SD_MODE": "slow"}):
            worker = threading.Thread(target=lambda: result.update(body=self.generate()[1]))
            worker.start()
            deadline = time.time() + 10
            while not imagegen.runtime.busy and time.time() < deadline:
                time.sleep(0.05)
            time.sleep(0.5)
            busy = self.client.post("/api/image/generate", json={"prompt": "again"})
            self.assertEqual(busy.status_code, 400)
            self.assertIn("already being generated", busy.get_json()["error"])
            self.assertEqual(self.client.post("/api/image/models/sdxs-512/uninstall").status_code, 400)
            started = time.time()
            self.assertEqual(self.client.post("/api/image/generate/cancel").status_code, 200)
            worker.join(10)
        self.assertLess(time.time() - started, 8)
        self.assertIn("cancelled", result["body"])
        self.assertFalse(imagegen.runtime.busy)
        self.assertEqual(self.client.post("/api/image/generate/cancel").status_code, 400)
        leftovers = {n for n in set(os.listdir(tempfile.gettempdir())) - before if n.startswith("ultron-image")}
        self.assertEqual(leftovers, set())
        self.assertEqual(self.client.get("/api/image/gallery").get_json()["images"], [])

    def test_gallery_delete_and_path_safety(self):
        _, body = self.generate()
        image = self.events(body)[-1][1]["image"]
        self.assertEqual(self.client.get("/image/files/..%2F..%2Fsecret.png").status_code, 404)
        self.assertEqual(self.client.delete("/api/image/gallery/../x").status_code, 404)
        self.assertEqual(self.client.delete(f"/api/image/gallery/{image['id']}").status_code, 200)
        self.assertEqual(self.client.get(image["url"]).status_code, 404)
        self.assertEqual(self.client.delete(f"/api/image/gallery/{image['id']}").status_code, 404)

    def test_progress_parser(self):
        self.assertEqual(imagegen.parse_step("\r  |==========>         | 3/20 - 1.23s/it\x1b[K"), ("sampling", 3, 20))
        self.assertEqual(imagegen.parse_step("|##################################################| 1130/1130 - 450.12MB/s"),
                         ("loading", 1130, 1130))
        self.assertIsNone(imagegen.parse_step("[INFO ] stable-diffusion.cpp:200 - loading model"))


if __name__ == "__main__":
    unittest.main()


class GpuTests(ImageTestCase):
    """GPU builds recorded by install-engines.sh, the setting, and CPU fallback."""

    def setUp(self):
        super().setUp()
        install_model(self.root, "sdxs-512")

    def write_build_info(self, backend, devices=(("Vulkan0", "Test GPU"), ("CPU", "unknown"))):
        with open(os.path.join(self.bin, "build-info.json"), "w") as handle:
            json.dump({"backend": backend, "devices": [{"name": n, "description": d} for n, d in devices]}, handle)

    def set_gpu(self, value):
        response = self.client.post("/settings", data={"gpu_acceleration": value}, headers={"Accept": "application/json"})
        self.assertEqual(response.status_code, 200)

    def test_cpu_build_runs_without_backend_flags(self):
        self.write_build_info("cpu", devices=(("CPU", "unknown"),))
        _, body = self.generate()
        self.assertIn("event: done", body)
        self.assertNotIn("--backend", self.last_args())
        self.assertIn('"label": "CPU"', body)

    def test_gpu_build_uses_gpu_and_records_device(self):
        self.write_build_info("vulkan")
        _, body = self.generate(low_memory=True)
        self.assertIn('"gpu": true', body)
        self.assertIn('"device": "GPU · Vulkan"', body)
        args = self.last_args()
        self.assertNotIn("--backend", args)
        self.assertIn("--offload-to-cpu", args)
        page = self.client.get("/image").get_data(as_text=True)
        self.assertIn("GPU · Vulkan · stable-diffusion.cpp", page)

    def test_gpu_off_in_settings_forces_cpu_backend(self):
        self.write_build_info("cuda", devices=(("CUDA0", "NVIDIA RTX"), ("CPU", "unknown")))
        self.set_gpu("off")
        _, body = self.generate(low_memory=True)
        self.assertIn("event: done", body)
        args = self.last_args()
        self.assertEqual(args[args.index("--backend") + 1], "cpu")
        self.assertNotIn("--offload-to-cpu", args)
        settings_page = self.client.get("/settings").get_data(as_text=True)
        self.assertIn("CPU only (GPU turned off in Settings)", settings_page)

    def test_failed_gpu_retries_once_on_cpu(self):
        self.write_build_info("vulkan")
        with mock.patch.dict(os.environ, {"FAKE_SD_MODE": "gpufail"}):
            _, body = self.generate()
        self.assertIn("event: done", body)
        self.assertIn("Device lost", body)          # the fallback reason is shown
        with open(self.args_log) as handle:
            runs = [json.loads(line) for line in handle.read().splitlines()]
        self.assertEqual(len(runs), 2)
        self.assertNotIn("--backend", runs[0])
        self.assertIn("--backend", runs[1])
        image = json.loads(body.split("event: done\ndata: ")[1].split("\n")[0])["image"]
        self.assertEqual(image["device"], "CPU")

    def test_cpu_errors_are_not_retried(self):
        self.write_build_info("vulkan")
        self.set_gpu("off")
        with mock.patch.dict(os.environ, {"FAKE_SD_MODE": "fail"}):
            _, body = self.generate()
        self.assertIn("could not load this model", body)
        with open(self.args_log) as handle:
            self.assertEqual(len(handle.read().splitlines()), 1)

    def test_invalid_gpu_setting_falls_back_to_auto(self):
        self.set_gpu("bogus")
        page = self.client.get("/settings").get_data(as_text=True)
        self.assertIn('<option value="auto" selected>', page)


class ImageTabScriptTests(unittest.TestCase):
    def test_generate_button_is_reenabled_from_final_field_state(self):
        path = os.path.join(os.path.dirname(__file__), "..", "ultron", "static", "js", "imagegen.js")
        with open(path, encoding="utf-8") as handle:
            source = handle.read()
        body = source[source.index("const setBusy"):source.index("const updateNegative")]
        # The button must be computed after the fields are re-enabled, and not
        # from modelSelect.disabled (which is still true while finishing a run).
        self.assertLess(body.index("forEach"), body.index("runButton.disabled ="))
        self.assertNotIn("modelSelect.disabled", body.split("runButton.disabled =")[1].split(";")[0])
