import io
import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest
import weakref
from unittest import mock

from ultron import create_app
from ultron.services import audio, hardware


def write_model(path, model_bytes=b"weights"):
    os.makedirs(path, exist_ok=True)
    files = {
        "model.bin": model_bytes,
        "config.json": b"{}",
        "tokenizer.json": b"{}",
        "vocabulary.txt": b"a\nb\n",
    }
    for name, data in files.items():
        with open(os.path.join(path, name), "wb") as handle:
            handle.write(data)
    return {name: len(data) for name, data in files.items()}


def install_model(root, model_id):
    path = os.path.join(root, model_id)
    sizes = write_model(path)
    with open(os.path.join(path, audio.MARKER_FILE), "w") as handle:
        json.dump({"files": sizes}, handle)


class FakeSegment:
    def __init__(self, start, end, text):
        self.start, self.end, self.text = start, end, text


class FakeWhisperModel:
    instances = []
    alive = 0

    def __init__(self, path, device, compute_type, cpu_threads):
        self.path, self.device, self.compute_type = path, device, compute_type
        self.calls = []
        self._alive_counted = True
        FakeWhisperModel.instances.append(weakref.ref(self))
        FakeWhisperModel.alive += 1

    def __del__(self):
        if getattr(self, "_alive_counted", False):
            FakeWhisperModel.alive -= 1
            self._alive_counted = False

    def transcribe(self, path, **kwargs):
        self.calls.append(kwargs)
        with open(path, "rb") as handle:
            data = handle.read()
        if data.startswith(b"BAD"):
            error = type("InvalidDataError", (Exception,), {})
            error.__module__ = "av.error"
            raise error("Invalid data found when processing input")
        info = types.SimpleNamespace(language="id", language_probability=0.98, duration=4.0)
        segments = (FakeSegment(0.0, 2.0, " Halo semuanya. "), FakeSegment(2.0, 4.0, "Apa kabar?"))
        return iter(segments), info


class AudioTestCase(unittest.TestCase):
    def setUp(self):
        keepalive_patch = mock.patch.dict(os.environ, {"ULTRON_AUDIO_KEEP_ALIVE": "300"})
        keepalive_patch.start()
        self.addCleanup(keepalive_patch.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = os.path.join(folder.name, "audio-models")
        os.makedirs(self.root)
        self.app = create_app({"TESTING": True, "DATABASE": os.path.join(folder.name, "test.db"),
                               "AUDIO_MODELS_DIR": self.root})
        self.client = self.app.test_client()

        fake_module = types.ModuleType("faster_whisper")
        fake_module.WhisperModel = FakeWhisperModel
        patcher = mock.patch.dict(sys.modules, {"faster_whisper": fake_module})
        patcher.start()
        self.addCleanup(patcher.stop)
        FakeWhisperModel.instances = []

        audio.runtime.unload()
        audio.downloads = audio.DownloadManager()
        self.addCleanup(audio.runtime.unload)
        # Keep Ollama out of the tests.
        ollama_patch = mock.patch.object(audio, "unload_ollama_specialists", return_value=[])
        self.unload_specialists = ollama_patch.start()
        self.addCleanup(ollama_patch.stop)

    def transcribe(self, data=b"RIFF....", filename="clip.wav", **form):
        payload = {"audio": (io.BytesIO(data), filename), **form}
        response = self.client.post("/api/audio/transcribe", data=payload, content_type="multipart/form-data")
        response.get_data()  # run the streamed transcription to completion
        return response


class CatalogTests(AudioTestCase):
    def test_catalog_offers_whisper_sizes_with_base_default(self):
        status = self.client.get("/api/audio/models").get_json()
        ids = [row["id"] for row in status["models"]]
        self.assertEqual(ids, ["tiny", "base", "small", "medium", "large-v3"])
        self.assertEqual(status["selected"], "base")
        self.assertTrue(all(row["state"] == "not_installed" for row in status["models"]))

    def test_engine_missing_marks_models_unavailable(self):
        with mock.patch.object(audio, "engine_available", return_value=False):
            status = self.client.get("/api/audio/models").get_json()
            self.assertFalse(status["engine_available"])
            self.assertTrue(all(row["state"] == "unavailable" for row in status["models"]))
            response = self.client.post("/api/audio/models/base/install")
            self.assertEqual(response.status_code, 400)
            self.assertIn("faster-whisper is not installed", response.get_json()["error"])

    def test_installed_requires_marker_and_matching_files(self):
        write_model(os.path.join(self.root, "base"))  # files but no marker
        self.assertFalse(audio.is_installed(self.root, "base"))
        install_model(self.root, "base")
        self.assertTrue(audio.is_installed(self.root, "base"))
        with open(os.path.join(self.root, "base", "model.bin"), "ab") as handle:
            handle.write(b"corrupt")
        self.assertFalse(audio.is_installed(self.root, "base"))

    def test_validation_reports_missing_and_truncated_files(self):
        path = os.path.join(self.root, "x")
        write_model(path)
        self.assertIsNone(audio.validate_model_dir(path))
        self.assertIn("incomplete", audio.validate_model_dir(path, {"model.bin": 999}))
        os.remove(os.path.join(path, "tokenizer.json"))
        self.assertIn("tokenizer.json", audio.validate_model_dir(path))

    def test_pages_render(self):
        self.assertEqual(self.client.get("/audio").status_code, 200)
        page = self.client.get("/settings").get_data(as_text=True)
        self.assertIn("Audio transcription", page)
        self.assertIn('data-audio-model="base"', page)

    def test_settings_saves_audio_model(self):
        self.client.post("/settings", data={"audio_model": "small"}, headers={"Accept": "application/json"})
        self.assertEqual(self.client.get("/api/audio/models").get_json()["selected"], "small")
        self.client.post("/settings", data={"audio_model": "../../etc"}, headers={"Accept": "application/json"})
        self.assertEqual(self.client.get("/api/audio/models").get_json()["selected"], "base")


class FakeProc:
    """Popen stand-in that writes model files into the output folder."""

    def __init__(self, output_dir, release, returncode=0, stderr=b"", payload=b"weights"):
        self.output_dir, self.release, self._rc = output_dir, release, returncode
        self.returncode = None
        self.stderr = io.BytesIO(stderr)
        self.payload = payload
        self.terminated = False

    def poll(self):
        if self.terminated:
            self.returncode = -15
        elif self.release.is_set():
            if self._rc == 0:
                write_model(self.output_dir, self.payload)
            self.returncode = self._rc
        return self.returncode

    def terminate(self):
        self.terminated = True


class DownloadTests(AudioTestCase):
    def run_download(self, model_id, expected=None, **proc_kwargs):
        release = threading.Event()
        procs = []

        def spawn(mid, output_dir):
            os.makedirs(output_dir, exist_ok=True)
            with open(os.path.join(output_dir, "model.bin.incomplete"), "wb") as handle:
                handle.write(b"x" * 3)
            proc = FakeProc(output_dir, release, **proc_kwargs)
            procs.append(proc)
            return proc

        patches = [
            mock.patch.object(audio, "_spawn_download", spawn),
            mock.patch.object(audio, "_expected_files", return_value=expected),
            mock.patch.object(audio.DownloadManager, "POLL_SECONDS", 0.01),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        response = self.client.post(f"/api/audio/models/{model_id}/install")
        return response, release, procs

    def wait_state(self, model_id, timeout=3):
        deadline = time.time() + timeout
        while time.time() < deadline:
            row = next(r for r in self.client.get("/api/audio/models").get_json()["models"] if r["id"] == model_id)
            if row["state"] != "downloading":
                return row
            time.sleep(0.02)
        self.fail("download did not finish")

    def test_install_reports_real_progress_then_installs(self):
        expected = {"model.bin": 7, "config.json": 2, "tokenizer.json": 2, "vocabulary.txt": 4}
        response, release, _ = self.run_download("base", expected)
        self.assertEqual(response.status_code, 200)
        time.sleep(0.1)
        row = next(r for r in self.client.get("/api/audio/models").get_json()["models"] if r["id"] == "base")
        self.assertEqual(row["state"], "downloading")
        self.assertEqual(row["download"]["total"], 15)
        self.assertEqual(row["download"]["downloaded"], 3)  # bytes actually on disk
        release.set()
        row = self.wait_state("base")
        self.assertEqual(row["state"], "installed")
        self.assertTrue(os.path.isfile(os.path.join(self.root, "base", audio.MARKER_FILE)))
        self.assertFalse(os.path.exists(os.path.join(self.root, ".partial-base")))
        again = self.client.post("/api/audio/models/base/install")
        self.assertEqual(again.status_code, 400)
        self.assertIn("already installed", again.get_json()["error"])

    def test_unknown_total_has_no_percentage(self):
        _, release, _ = self.run_download("tiny", None)
        time.sleep(0.05)
        row = next(r for r in self.client.get("/api/audio/models").get_json()["models"] if r["id"] == "tiny")
        self.assertIsNone(row["download"]["total"])
        release.set()
        self.assertEqual(self.wait_state("tiny")["state"], "installed")

    def test_download_child_streams_to_disk_without_xet(self):
        captured = {}

        def fake_popen(args, **kwargs):
            captured.update(kwargs)
            return mock.Mock()

        with mock.patch.object(audio.subprocess, "Popen", fake_popen):
            audio._spawn_download("tiny", "/tmp/out")
        self.assertEqual(captured["env"].get("HF_HUB_DISABLE_XET"), "1")

    def test_dir_bytes_ignores_hub_bookkeeping_but_counts_incomplete(self):
        with tempfile.TemporaryDirectory() as root:
            cache = os.path.join(root, ".cache", "huggingface", "download")
            os.makedirs(cache)
            for name, size in (("model.bin.incomplete", 1000), ("model.bin.metadata", 120),
                               ("model.bin.lock", 0)):
                with open(os.path.join(cache, name), "wb") as handle:
                    handle.write(b"x" * size)
            with open(os.path.join(root, "config.json"), "wb") as handle:
                handle.write(b"x" * 50)
            self.assertEqual(audio._dir_bytes(root), 1050)

    def test_only_one_download_at_a_time(self):
        _, release, _ = self.run_download("base")
        second = self.client.post("/api/audio/models/small/install")
        self.assertEqual(second.status_code, 400)
        self.assertIn("already downloading", second.get_json()["error"])
        release.set()
        self.wait_state("base")

    def test_cancel_stops_and_removes_partial_files(self):
        _, _release, procs = self.run_download("small")
        time.sleep(0.05)
        self.assertEqual(self.client.post("/api/audio/models/small/cancel").status_code, 200)
        row = self.wait_state("small")
        self.assertEqual(row["state"], "not_installed")
        self.assertEqual(row["download"]["status"], "cancelled")
        self.assertTrue(procs[0].terminated)
        self.assertFalse(os.path.exists(os.path.join(self.root, ".partial-small")))

    def test_failed_download_is_not_marked_installed(self):
        _, release, _ = self.run_download("base", returncode=1, stderr=b"requests.exceptions.ConnectionError: Max retries")
        release.set()
        row = self.wait_state("base")
        self.assertEqual(row["state"], "not_installed")
        self.assertIn("internet connection", row["download"]["error"])
        self.assertFalse(audio.is_installed(self.root, "base"))

    def test_truncated_download_fails_verification(self):
        expected = {"model.bin": 1000, "config.json": 2, "tokenizer.json": 2, "vocabulary.txt": 4}
        _, release, _ = self.run_download("base", expected)
        release.set()
        row = self.wait_state("base")
        self.assertEqual(row["download"]["status"], "failed")
        self.assertIn("verification", row["download"]["error"])
        self.assertFalse(audio.is_installed(self.root, "base"))

    def test_uninstall_removes_model(self):
        install_model(self.root, "tiny")
        self.assertEqual(self.client.post("/api/audio/models/tiny/uninstall").status_code, 200)
        self.assertFalse(os.path.exists(os.path.join(self.root, "tiny")))
        self.assertEqual(self.client.post("/api/audio/models/tiny/uninstall").status_code, 400)

    def test_rejects_unknown_model_ids(self):
        for action in ("install", "cancel", "uninstall"):
            self.assertEqual(self.client.post(f"/api/audio/models/evil/{action}").status_code, 400)


class TranscriptionTests(AudioTestCase):
    def test_transcribes_with_cpu_int8_and_keeps_language(self):
        install_model(self.root, "base")
        body = self.transcribe().get_data(as_text=True)
        self.assertIn("event: info", body)
        self.assertIn('"language": "id"', body)
        self.assertIn('"text": "Halo semuanya.\\nApa kabar?"', body)
        model = FakeWhisperModel.instances[0]()
        self.assertEqual((model.device, model.compute_type), ("cpu", "int8"))
        self.assertEqual(model.calls[0]["task"], "transcribe")
        self.assertNotIn("language", model.calls[0])  # auto-detect, no forced language
        self.unload_specialists.assert_called_once()

    def test_reuses_loaded_model_when_keepalive_is_configured(self):
        install_model(self.root, "base")
        install_model(self.root, "tiny")
        with mock.patch.dict(os.environ, {"ULTRON_AUDIO_KEEP_ALIVE": "300"}):
            self.transcribe()
            self.transcribe()
            self.assertEqual(len(FakeWhisperModel.instances), 1)
            self.assertEqual(self.unload_specialists.call_count, 2)
            self.transcribe(model="tiny")
        self.assertEqual(len(FakeWhisperModel.instances), 2)
        self.assertEqual(audio.runtime.loaded_model_id, "tiny")
        import gc
        gc.collect()
        self.assertEqual(FakeWhisperModel.alive, 1)

    def test_default_keepalive_is_limited_to_tiny_and_base_models(self):
        install_model(self.root, "base")
        install_model(self.root, "small")
        with mock.patch.dict(os.environ, {}, clear=True):
            self.transcribe()
            self.assertEqual(audio._keep_alive_seconds("tiny"), 60)
            self.assertEqual(audio._keep_alive_seconds("base"), 60)
            self.assertEqual(audio._keep_alive_seconds("small"), 0)
        self.assertEqual(audio.runtime.loaded_model_id, "base")
        audio.runtime.unload()
        with mock.patch.dict(os.environ, {}, clear=True):
            self.transcribe(model="small")
        self.assertIsNone(audio.runtime.loaded_model_id)

    def test_unloads_after_idle_timeout(self):
        install_model(self.root, "base")
        with mock.patch.dict(os.environ, {"ULTRON_AUDIO_KEEP_ALIVE": "0.05"}):
            self.transcribe()
            self.assertEqual(audio.runtime.loaded_model_id, "base")
            time.sleep(0.2)
        self.assertIsNone(audio.runtime.loaded_model_id)

    def test_keep_alive_zero_unloads_immediately(self):
        install_model(self.root, "base")
        with mock.patch.dict(os.environ, {"ULTRON_AUDIO_KEEP_ALIVE": "0"}):
            self.transcribe()
        self.assertIsNone(audio.runtime.loaded_model_id)

    def test_uninstall_unloads_model(self):
        install_model(self.root, "base")
        self.transcribe()
        self.client.post("/api/audio/models/base/uninstall")
        self.assertIsNone(audio.runtime.loaded_model_id)

    def test_errors_are_readable(self):
        response = self.transcribe()
        self.assertEqual(response.status_code, 400)
        self.assertIn("not installed", response.get_json()["error"])
        install_model(self.root, "base")
        self.assertIn("Unsupported audio type", self.transcribe(filename="notes.txt").get_json()["error"])
        self.assertIn("empty", self.transcribe(data=b"").get_json()["error"])
        self.assertIn("Choose an audio file", self.client.post("/api/audio/transcribe").get_json()["error"])
        body = self.transcribe(data=b"BAD data").get_data(as_text=True)
        self.assertIn("could not be read as audio", body)

    def test_temp_upload_is_deleted(self):
        install_model(self.root, "base")
        before = set(os.listdir(tempfile.gettempdir()))
        self.transcribe()
        leftovers = {n for n in set(os.listdir(tempfile.gettempdir())) - before if n.startswith("ultron-audio-")}
        self.assertEqual(leftovers, set())

    def test_large_uploads_are_allowed_past_app_limit(self):
        install_model(self.root, "base")
        big = b"RIFF" + b"0" * (17 * 1024 * 1024)
        self.assertIn("event: done", self.transcribe(data=big).get_data(as_text=True))

    def test_busy_runtime_rejects_second_request(self):
        install_model(self.root, "base")
        audio.runtime.busy = True
        try:
            response = self.transcribe()
        finally:
            audio.runtime.busy = False
        self.assertEqual(response.status_code, 400)
        self.assertIn("already running", response.get_json()["error"])


if __name__ == "__main__":
    unittest.main()


class GpuTranscriptionTests(AudioTestCase):
    def setUp(self):
        super().setUp()
        install_model(self.root, "base")
        audio.runtime.gpu_error = None
        self.addCleanup(setattr, audio.runtime, "gpu_error", None)
        cuda = mock.patch.object(hardware, "cuda_device_count", return_value=1)
        cuda.start()
        self.addCleanup(cuda.stop)
        names = mock.patch.object(hardware, "nvidia_gpu_names", return_value=["NVIDIA RTX 3060"])
        names.start()
        self.addCleanup(names.stop)
        preload = mock.patch.object(hardware, "preload_cuda_libraries", return_value=0)
        preload.start()
        self.addCleanup(preload.stop)

    def test_uses_cuda_float16_when_a_gpu_is_available(self):
        body = self.transcribe().get_data(as_text=True)
        self.assertIn('"device": "cuda"', body)
        model = FakeWhisperModel.instances[-1]()
        self.assertEqual((model.device, model.compute_type), ("cuda", "float16"))
        page = self.client.get("/audio").get_data(as_text=True)
        self.assertIn("GPU · NVIDIA RTX 3060 · FLOAT16", page)

    def test_gpu_off_in_settings_uses_cpu(self):
        self.client.post("/settings", data={"gpu_acceleration": "off"}, headers={"Accept": "application/json"})
        self.transcribe()
        model = FakeWhisperModel.instances[-1]()
        self.assertEqual((model.device, model.compute_type), ("cpu", "int8"))

    def test_cuda_load_failure_falls_back_to_cpu(self):
        original = FakeWhisperModel.__init__

        def init(model, path, device, compute_type, cpu_threads):
            if device == "cuda":
                raise RuntimeError("CUDA failed with error no CUDA-capable device is detected")
            original(model, path, device, compute_type, cpu_threads)

        with mock.patch.object(FakeWhisperModel, "__init__", init):
            body = self.transcribe().get_data(as_text=True)
        self.assertIn('"text": "Halo semuanya.\\nApa kabar?"', body)
        self.assertEqual(FakeWhisperModel.instances[-1]().device, "cpu")
        self.assertIn("could not be used", audio.runtime.device_status()["detail"])

    def test_missing_cuda_libraries_at_transcribe_time_fall_back_to_cpu(self):
        original = FakeWhisperModel.transcribe

        def transcribe(model, path, **kwargs):
            if model.device == "cuda":
                raise RuntimeError("Library libcublas.so.12 is not found or cannot be loaded")
            return original(model, path, **kwargs)

        with mock.patch.object(FakeWhisperModel, "transcribe", transcribe):
            body = self.transcribe().get_data(as_text=True)
        self.assertIn('"text": "Halo semuanya.\\nApa kabar?"', body)
        self.assertEqual(body.count("event: info"), 1)
        self.assertEqual(FakeWhisperModel.instances[-1]().device, "cpu")

    def test_env_override_still_wins(self):
        with mock.patch.dict(os.environ, {"ULTRON_AUDIO_DEVICE": "cpu", "ULTRON_AUDIO_COMPUTE_TYPE": "int16"}):
            self.transcribe()
        model = FakeWhisperModel.instances[-1]()
        self.assertEqual((model.device, model.compute_type), ("cpu", "int16"))
