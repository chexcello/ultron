import io
import json
import os
import tempfile
import threading
import time
import unittest
from unittest import mock

from ultron import create_app
from ultron.services import audio, model_store
from tests import fakes


def install_model(root, model_id, data=None):
    """Write a model file and marker as a finished install would."""
    meta = audio.AUDIO_MODELS[model_id]
    os.makedirs(root, exist_ok=True)
    path = audio.model_path(root, model_id)
    with open(path, "wb") as handle:
        handle.truncate(meta["size"])  # sparse: no real bytes needed
    with open(path + model_store.MARKER_SUFFIX, "w") as handle:
        json.dump({"sha256": meta["sha256"], "size": meta["size"]}, handle)


class AudioTestCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.root = os.path.join(folder.name, "audio-models")
        os.makedirs(self.root)
        self.bin = os.path.join(folder.name, "bin")
        os.makedirs(self.bin)
        self.whisper = fakes.write_script(self.bin, "whisper-cli", fakes.FAKE_WHISPER)
        self.ffmpeg = fakes.write_script(self.bin, "ffmpeg", fakes.FAKE_FFMPEG)
        self.args_log = os.path.join(folder.name, "whisper-args.log")
        env = mock.patch.dict(os.environ, {
            "ULTRON_WHISPER_CLI": self.whisper,
            "ULTRON_FFMPEG": self.ffmpeg,
            "FAKE_WHISPER_LOG": self.args_log,
            "FAKE_WHISPER_MODE": "ok",
        })
        env.start()
        self.addCleanup(env.stop)

        self.app = create_app({"TESTING": True, "DATABASE": os.path.join(folder.name, "test.db"),
                               "AUDIO_MODELS_DIR": self.root,
                               "IMAGE_MODELS_DIR": os.path.join(folder.name, "image-models"),
                               "GENERATED_IMAGES_DIR": os.path.join(folder.name, "images"),
                               "ENGINES_DIR": os.path.join(folder.name, "engines")})
        self.client = self.app.test_client()

        audio.downloads = model_store.ModelStore(audio.AUDIO_MODELS, error_cls=audio.AudioError, kind="audio model")
        audio.runtime = audio.WhisperRuntime()
        # Keep Ollama out of the tests.
        ollama_patch = mock.patch.object(audio, "unload_ollama_specialists", return_value=[])
        self.unload_specialists = ollama_patch.start()
        self.addCleanup(ollama_patch.stop)

    def transcribe(self, data=b"RIFF....", filename="clip.wav", **form):
        payload = {"audio": (io.BytesIO(data), filename), **form}
        response = self.client.post("/api/audio/transcribe", data=payload, content_type="multipart/form-data")
        response.get_data()  # run the streamed transcription to completion
        return response

    def last_args(self):
        with open(self.args_log) as handle:
            return json.loads(handle.read().splitlines()[-1])


class CatalogTests(AudioTestCase):
    def test_catalog_offers_ggml_models_with_small_default(self):
        status = self.client.get("/api/audio/models").get_json()
        ids = [row["id"] for row in status["models"]]
        self.assertEqual(ids[0], "tiny-q5_1")
        self.assertIn("base-q5_1", ids)
        self.assertEqual(status["selected"], "base-q5_1")
        self.assertEqual(status["engine"], "whisper.cpp")
        self.assertTrue(status["engine_available"])
        self.assertTrue(all(row["state"] == "not_installed" for row in status["models"]))
        for meta in audio.AUDIO_MODELS.values():
            self.assertTrue(meta["file"].startswith("ggml-") and meta["file"].endswith(".bin"))
            self.assertEqual(meta["repo"], "ggerganov/whisper.cpp")
            self.assertEqual(len(meta["sha256"]), 64)

    def test_engine_missing_is_reported(self):
        with mock.patch.dict(os.environ, {"ULTRON_WHISPER_CLI": os.path.join(self.bin, "missing")}):
            status = self.client.get("/api/audio/models").get_json()
            self.assertFalse(status["engine_available"])
            self.assertIn("whisper.cpp is not installed", status["engine_error"])
            install_model(self.root, "base-q5_1")
            response = self.transcribe()
            self.assertEqual(response.status_code, 400)
            self.assertIn("install-engines.sh", response.get_json()["error"])

    def test_engine_found_in_engines_dir_and_path(self):
        from ultron.services import engines

        with mock.patch.dict(os.environ, {"ULTRON_WHISPER_CLI": ""}):
            engines_bin = os.path.join(self.app.config["ENGINES_DIR"], "whisper.cpp")
            os.makedirs(engines_bin)
            fakes.write_script(engines_bin, "whisper-cli", "print('hi')\n")
            self.assertEqual(audio.engine_path(), os.path.join(engines_bin, "whisper-cli"))
            self.assertEqual(engines.engine_dir(engines.WHISPER), engines_bin)

    def test_installed_requires_marker_and_matching_size(self):
        path = audio.model_path(self.root, "base-q5_1")
        with open(path, "wb") as handle:
            handle.write(b"x")
        self.assertFalse(audio.is_installed(self.root, "base-q5_1"))  # no marker
        install_model(self.root, "base-q5_1")
        self.assertTrue(audio.is_installed(self.root, "base-q5_1"))
        with open(path, "ab") as handle:
            handle.write(b"corrupt")
        self.assertFalse(audio.is_installed(self.root, "base-q5_1"))

    def test_old_faster_whisper_folders_are_not_installed_models(self):
        legacy = os.path.join(self.root, "base")
        os.makedirs(legacy)
        with open(os.path.join(legacy, "model.bin"), "wb") as handle:
            handle.write(b"ctranslate2")
        self.assertFalse(audio.is_installed(self.root, "base"))

    def test_pages_render(self):
        page = self.client.get("/audio").get_data(as_text=True)
        self.assertIn("whisper.cpp", page)
        self.assertNotIn("faster-whisper", page)
        page = self.client.get("/settings").get_data(as_text=True)
        self.assertIn("Audio transcription", page)
        self.assertIn('data-audio-model="base-q5_1"', page)
        self.assertNotIn("faster-whisper", page)

    def test_settings_saves_audio_model(self):
        self.client.post("/settings", data={"audio_model": "small-q5_1"}, headers={"Accept": "application/json"})
        self.assertEqual(self.client.get("/api/audio/models").get_json()["selected"], "small-q5_1")
        self.client.post("/settings", data={"audio_model": "../../etc"}, headers={"Accept": "application/json"})
        self.assertEqual(self.client.get("/api/audio/models").get_json()["selected"], "base-q5_1")


class DownloadTests(AudioTestCase):
    """Downloads go through the shared model store with a fake HTTP layer."""

    def use_catalog(self, data, model_id="mini"):
        catalog = {model_id: fakes.fake_catalog_entry(data, label="Mini", file="ggml-mini.bin")}
        patcher = mock.patch.dict(audio.AUDIO_MODELS, catalog, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        audio.downloads = model_store.ModelStore(audio.AUDIO_MODELS, error_cls=audio.AudioError, kind="audio model")
        return catalog[model_id]

    def wait_state(self, model_id, timeout=5):
        audio.downloads.wait(model_id, timeout)
        return next(r for r in self.client.get("/api/audio/models").get_json()["models"] if r["id"] == model_id)

    def test_install_downloads_verifies_and_installs(self):
        data = os.urandom(3 * 1024 * 1024 + 17)
        self.use_catalog(data)
        seen = []
        with mock.patch.object(model_store.ModelStore, "_open",
                               lambda store, url, offset: (seen.append((url, offset)), fakes.FakeResponse(data))[1]):
            response = self.client.post("/api/audio/models/mini/install")
            self.assertEqual(response.status_code, 200)
            row = self.wait_state("mini")
        self.assertEqual(row["state"], "installed")
        self.assertEqual(row["download"]["downloaded"], len(data))
        self.assertEqual(seen[0], ("https://huggingface.co/test/repo/resolve/main/ggml-mini.bin", 0))
        self.assertTrue(audio.is_installed(self.root, "mini"))
        self.assertFalse(os.path.exists(audio.model_path(self.root, "mini") + model_store.PARTIAL_SUFFIX))
        again = self.client.post("/api/audio/models/mini/install")
        self.assertEqual(again.status_code, 400)
        self.assertIn("already installed", again.get_json()["error"])

    def test_progress_is_real_bytes(self):
        data = os.urandom(4 * 1024 * 1024)
        self.use_catalog(data)
        gate = threading.Event()
        first_chunk = threading.Event()

        def hook(block):
            first_chunk.set()
            gate.wait(5)

        with mock.patch.object(model_store.ModelStore, "_open",
                               lambda store, url, offset: fakes.FakeResponse(data, chunk_hook=hook)):
            self.client.post("/api/audio/models/mini/install")
            first_chunk.wait(5)
            time.sleep(0.05)
            row = next(r for r in self.client.get("/api/audio/models").get_json()["models"] if r["id"] == "mini")
            self.assertEqual(row["state"], "downloading")
            self.assertEqual(row["download"]["total"], len(data))
            self.assertLess(row["download"]["downloaded"], len(data))
            gate.set()
            self.assertEqual(self.wait_state("mini")["state"], "installed")

    def test_interrupted_download_resumes_with_range(self):
        data = os.urandom(2 * 1024 * 1024 + 5)
        self.use_catalog(data)
        partial = audio.model_path(self.root, "mini") + model_store.PARTIAL_SUFFIX
        with open(partial, "wb") as handle:
            handle.write(data[:1000])
        offsets = []

        def opener(store, url, offset):
            offsets.append(offset)
            return fakes.FakeResponse(data[offset:], status=206)

        with mock.patch.object(model_store.ModelStore, "_open", opener):
            self.client.post("/api/audio/models/mini/install")
            row = self.wait_state("mini")
        self.assertEqual(offsets, [1000])
        self.assertEqual(row["state"], "installed")

    def test_server_ignoring_range_restarts_cleanly(self):
        data = os.urandom(1024 * 1024 + 3)
        self.use_catalog(data)
        partial = audio.model_path(self.root, "mini") + model_store.PARTIAL_SUFFIX
        with open(partial, "wb") as handle:
            handle.write(b"garbage-garbage")
        with mock.patch.object(model_store.ModelStore, "_open", lambda store, url, offset: fakes.FakeResponse(data)):
            self.client.post("/api/audio/models/mini/install")
            self.assertEqual(self.wait_state("mini")["state"], "installed")

    def test_checksum_mismatch_is_not_installed(self):
        data = os.urandom(1024 * 64)
        self.use_catalog(data)
        corrupt = bytes([data[0] ^ 1]) + data[1:]
        with mock.patch.object(model_store.ModelStore, "_open", lambda store, url, offset: fakes.FakeResponse(corrupt)):
            self.client.post("/api/audio/models/mini/install")
            row = self.wait_state("mini")
        self.assertEqual(row["download"]["status"], "failed")
        self.assertIn("SHA-256", row["download"]["error"])
        self.assertFalse(audio.is_installed(self.root, "mini"))
        self.assertFalse(os.path.exists(audio.model_path(self.root, "mini") + model_store.PARTIAL_SUFFIX))

    def test_short_download_keeps_partial_for_resume(self):
        data = os.urandom(1024 * 64)
        self.use_catalog(data)
        with mock.patch.object(model_store.ModelStore, "_open",
                               lambda store, url, offset: fakes.FakeResponse(data[:1000])):
            self.client.post("/api/audio/models/mini/install")
            row = self.wait_state("mini")
        self.assertEqual(row["download"]["status"], "failed")
        self.assertIn("resume", row["download"]["error"])
        self.assertEqual(row["partial_bytes"], 1000)

    def test_network_errors_are_readable(self):
        from urllib import error as urlerror

        self.use_catalog(b"abc")
        for exc, text in ((urlerror.URLError("Name resolution failed"), "internet connection"),
                          (fakes.http_error(404), "not found"),
                          (fakes.http_error(503), "HTTP 503")):
            def opener(store, url, offset, exc=exc):
                raise exc

            with mock.patch.object(model_store.ModelStore, "_open", opener):
                self.client.post("/api/audio/models/mini/install")
                row = self.wait_state("mini")
            self.assertEqual(row["state"], "not_installed")
            self.assertIn(text, row["download"]["error"])

    def test_only_one_download_at_a_time_and_cancel_removes_partial(self):
        data = os.urandom(4 * 1024 * 1024)
        self.use_catalog(data)
        gate = threading.Event()
        with mock.patch.object(model_store.ModelStore, "_open",
                               lambda store, url, offset: fakes.FakeResponse(data, chunk_hook=lambda b: gate.wait(5))):
            self.client.post("/api/audio/models/mini/install")
            second = self.client.post("/api/audio/models/mini/install")
            self.assertEqual(second.status_code, 400)
            self.assertIn("already downloading", second.get_json()["error"])
            self.assertEqual(self.client.post("/api/audio/models/mini/uninstall").status_code, 400)
            self.assertEqual(self.client.post("/api/audio/models/mini/cancel").status_code, 200)
            gate.set()
            row = self.wait_state("mini")
        self.assertEqual(row["download"]["status"], "cancelled")
        self.assertEqual(row["state"], "not_installed")
        self.assertFalse(os.path.exists(audio.model_path(self.root, "mini") + model_store.PARTIAL_SUFFIX))
        self.assertEqual(self.client.post("/api/audio/models/mini/cancel").status_code, 400)

    def test_uninstall_removes_model(self):
        install_model(self.root, "tiny-q5_1")
        self.assertEqual(self.client.post("/api/audio/models/tiny-q5_1/uninstall").status_code, 200)
        self.assertFalse(os.path.exists(audio.model_path(self.root, "tiny-q5_1")))
        self.assertEqual(self.client.post("/api/audio/models/tiny-q5_1/uninstall").status_code, 400)

    def test_rejects_unknown_model_ids(self):
        for action in ("install", "cancel", "uninstall"):
            self.assertEqual(self.client.post(f"/api/audio/models/evil/{action}").status_code, 400)
        self.assertIn(self.client.post("/api/audio/models/..%2F..%2Fetc/install").status_code, (400, 404))

    def test_nothing_downloads_automatically(self):
        with mock.patch.object(model_store.ModelStore, "_open", side_effect=AssertionError("no download")):
            self.client.get("/audio")
            self.client.get("/settings")
            self.client.get("/api/audio/models")
            self.transcribe()


class TranscriptionTests(AudioTestCase):
    def test_streams_segments_language_and_progress(self):
        install_model(self.root, "base-q5_1")
        body = self.transcribe(filename="clip.m4a").get_data(as_text=True)
        self.assertIn("event: meta", body)
        self.assertIn('"language": "id"', body)
        self.assertIn('"duration": 4.0', body)  # read from the converted WAV
        self.assertIn("event: progress", body)
        self.assertIn('"percent": 100', body)
        self.assertIn('"start": 2.0, "end": 4.0, "text": "Apa kabar?"', body)
        self.assertIn('"text": "Halo semuanya.\\nApa kabar?"', body)
        self.assertLess(body.index("event: segment"), body.index("event: done"))
        args = self.last_args()
        self.assertEqual(args[args.index("-l") + 1], "auto")  # keep the spoken language
        self.assertNotIn("-tr", args)
        self.assertIn("-ng", args)  # CPU by default
        self.assertTrue(args[args.index("-m") + 1].endswith("ggml-base-q5_1.bin"))
        self.unload_specialists.assert_called_once()

    def test_native_formats_skip_ffmpeg_when_missing(self):
        install_model(self.root, "base-q5_1")
        with mock.patch.dict(os.environ, {"ULTRON_FFMPEG": os.path.join(self.bin, "nope")}), \
                mock.patch.object(audio.shutil, "which", return_value=None):
            body = self.transcribe(filename="clip.mp3").get_data(as_text=True)
            self.assertIn("event: done", body)
            self.assertTrue(self.last_args()[self.last_args().index("-f") + 1].endswith(".mp3"))
            body = self.transcribe(filename="clip.opus").get_data(as_text=True)
            self.assertIn("FFmpeg is needed", body)
            self.assertFalse(self.client.get("/api/audio/models").get_json()["ffmpeg_available"])

    def test_errors_are_readable(self):
        response = self.transcribe()
        self.assertEqual(response.status_code, 400)
        self.assertIn("not installed", response.get_json()["error"])
        install_model(self.root, "base-q5_1")
        self.assertIn("Unsupported audio type", self.transcribe(filename="notes.txt").get_json()["error"])
        self.assertIn("empty", self.transcribe(data=b"").get_json()["error"])
        self.assertIn("Choose an audio file", self.client.post("/api/audio/transcribe").get_json()["error"])
        body = self.transcribe(data=b"BAD data", filename="x.ogg").get_data(as_text=True)
        self.assertIn("could not be read as audio", body)  # ffmpeg rejected it
        with mock.patch.dict(os.environ, {"FAKE_WHISPER_MODE": "bad"}):
            body = self.transcribe().get_data(as_text=True)
        self.assertIn("could not be read as audio", body)
        with mock.patch.dict(os.environ, {"FAKE_WHISPER_MODE": "oom"}):
            body = self.transcribe().get_data(as_text=True)
        self.assertIn("Not enough memory", body)
        self.assertFalse(audio.runtime.busy)

    def test_temp_files_are_deleted(self):
        install_model(self.root, "base-q5_1")
        before = set(os.listdir(tempfile.gettempdir()))
        self.transcribe(filename="clip.webm")
        with mock.patch.dict(os.environ, {"FAKE_WHISPER_MODE": "bad"}):
            self.transcribe()
        leftovers = {n for n in set(os.listdir(tempfile.gettempdir())) - before if n.startswith("ultron-audio")}
        self.assertEqual(leftovers, set())

    def test_large_uploads_are_allowed_past_app_limit(self):
        install_model(self.root, "base-q5_1")
        big = b"RIFF" + b"0" * (17 * 1024 * 1024)
        self.assertIn("event: done", self.transcribe(data=big).get_data(as_text=True))

    def test_cancel_stops_whisper_and_cleans_up(self):
        install_model(self.root, "base-q5_1")
        pidfile = os.path.join(self.folder, "pid")
        result = {}
        before = set(os.listdir(tempfile.gettempdir()))
        with mock.patch.dict(os.environ, {"FAKE_WHISPER_MODE": "slow", "FAKE_WHISPER_PIDFILE": pidfile}):
            worker = threading.Thread(target=lambda: result.update(body=self.transcribe().get_data(as_text=True)))
            worker.start()
            deadline = time.time() + 10
            while not os.path.exists(pidfile) and time.time() < deadline:
                time.sleep(0.05)
            time.sleep(0.2)
            busy = self.client.post("/api/audio/transcribe", data={"audio": (io.BytesIO(b"RIFF"), "b.wav")},
                                    content_type="multipart/form-data")
            self.assertEqual(busy.status_code, 400)
            self.assertIn("already running", busy.get_json()["error"])
            started = time.time()
            self.assertEqual(self.client.post("/api/audio/transcribe/cancel").status_code, 200)
            worker.join(10)
        self.assertLess(time.time() - started, 8)
        self.assertIn("cancelled", result["body"])
        self.assertIn('"partial": "Halo semuanya."', result["body"])
        with open(pidfile) as handle:
            pid = int(handle.read())
        with self.assertRaises(OSError):
            os.kill(pid, 0)
        self.assertFalse(audio.runtime.busy)
        self.assertEqual(self.client.post("/api/audio/transcribe/cancel").status_code, 400)
        leftovers = {n for n in set(os.listdir(tempfile.gettempdir())) - before if n.startswith("ultron-audio")}
        self.assertEqual(leftovers, set())

    def test_uninstall_blocked_while_transcribing(self):
        install_model(self.root, "base-q5_1")
        audio.runtime.busy = True
        audio.runtime.loaded_model_id = "base-q5_1"
        try:
            self.assertEqual(self.client.post("/api/audio/models/base-q5_1/uninstall").status_code, 400)
            response = self.transcribe()
            self.assertIn("already running", response.get_json()["error"])
        finally:
            audio.runtime.busy = False
            audio.runtime.loaded_model_id = None

    def test_parsers(self):
        self.assertEqual(audio.parse_segment("[00:01:02.500 --> 01:00:00.000]   Hi there "),
                         {"start": 62.5, "end": 3600.0, "text": "Hi there"})
        self.assertIsNone(audio.parse_segment("whisper_init: loading"))
        self.assertEqual(audio.parse_language("whisper_full_with_state: auto-detected language: en (p = 0.98)"),
                         ("en", 0.98))
        self.assertEqual(audio.parse_progress("whisper_print_progress_callback: progress =  45%"), 45)


if __name__ == "__main__":
    unittest.main()
