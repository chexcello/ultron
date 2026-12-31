"""Local text-to-image generation with stable-diffusion.cpp.

Image models are GGUF files stored in their own directory
(``IMAGE_MODELS_DIR``, by default ``instance/models/image``), separate from the
Ollama, OCR, vision and audio models. This module owns:

* the catalog of small Stable Diffusion checkpoints Ultron offers, each with
  the sampler settings it was made for,
* installing / cancelling / uninstalling them on explicit request through the
  shared :mod:`model_store`,
* running ``sd-cli`` for one image at a time, streaming its real step
  progress, and stopping it on cancel. When install-engines.sh installed a
  GPU build (CUDA, Vulkan, ROCm or Metal) and GPU use is allowed in Settings,
  the image is made on the GPU; if the GPU fails before sampling starts, the
  same image is retried once on the CPU, and
* the local gallery of generated images (PNG plus a JSON sidecar).

sd-cli loads the model when it starts and frees all of its memory when it
exits, so no image model stays resident in RAM between generations.
"""

import json
import os
import queue
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time

from . import engines
from .model_store import ModelError, ModelStore

DEFAULT_IMAGE_MODEL = "sdxs-512"


class ImageGenError(ModelError):
    """A user-facing image generation or model-management failure."""


# Sizes and SHA-256 come from the Hugging Face repository listings. Each model
# carries the settings it was trained/distilled for; the UI starts from them.
IMAGE_MODELS = {
    "sdxs-512": {
        "label": "SDXS 512 (Q8_0)",
        "repo": "concedo/sdxs-512-tinySDdistilled-GGUF",
        "file": "sdxs-512-tinySDdistilled_Q8_0.gguf",
        "size": 682847200,
        "sha256": "409ab23582ee074c6b9d5395784fc0741b0599fb9d138686c69087c71678eb6a",
        "note": "Smallest and fastest: one step at 512×512. Recommended for low-end PCs.",
        "defaults": {"width": 512, "height": 512, "steps": 1, "cfg_scale": 1.0, "sampler": "euler_a"},
        "negative_prompt": False,
    },
    "sd-turbo": {
        "label": "SD-Turbo (Q8_0)",
        "repo": "Green-Sky/SD-Turbo-GGUF",
        "file": "sd_turbo-f16-q8_0.gguf",
        "size": 2023745376,
        "sha256": "d50be7655f0a554cf8041c145d88b210bd5f3c545423119dee62ae08cae51580",
        "note": "Better detail in a few steps. Needs about 3 GB of free RAM.",
        "defaults": {"width": 512, "height": 512, "steps": 4, "cfg_scale": 1.0, "sampler": "euler_a"},
        "negative_prompt": False,
    },
    "sd15-q4_0": {
        "label": "Stable Diffusion 1.5 (Q4_0)",
        "repo": "second-state/stable-diffusion-v1-5-GGUF",
        "file": "stable-diffusion-v1-5-pruned-emaonly-Q4_0.gguf",
        "size": 1566768416,
        "sha256": "b8944e9fe0b69b36ae1b5bb0185b3a7b8ef14347fe0fa9af6c64c4829022261f",
        "note": "Classic SD 1.5 with negative prompts. Slow on CPU (20 steps).",
        "defaults": {"width": 512, "height": 512, "steps": 20, "cfg_scale": 7.0, "sampler": "euler_a"},
        "negative_prompt": True,
    },
}

SAMPLERS = ("euler_a", "euler", "heun", "dpm2", "dpm++2m", "lcm")
SIZES = (256, 320, 384, 448, 512, 576, 640, 704, 768)
MAX_STEPS = 50
MAX_PROMPT = 2000
MAX_SEED = 2 ** 31 - 1
IMAGE_ID_RE = re.compile(r"^[0-9]{8}-[0-9]{6}-[0-9a-f]{8}$")

downloads = ModelStore(IMAGE_MODELS, error_cls=ImageGenError, kind="image model")


# ---------------------------------------------------------------------------
# Catalog and engine
# ---------------------------------------------------------------------------

def valid_model_id(model_id):
    return downloads.valid(model_id)


def engine_path():
    return engines.find(engines.STABLE_DIFFUSION)


def engine_available():
    return engine_path() is not None


ENGINE_MISSING_MESSAGE = engines.missing_message(engines.STABLE_DIFFUSION)


def model_path(root, model_id):
    return downloads.path(root, model_id)


def is_installed(root, model_id):
    return downloads.is_installed(root, model_id)


def model_statuses(root):
    engine = engine_available()
    rows = downloads.rows(root, True, runtime.loaded_model_id)
    for row in rows:
        meta = IMAGE_MODELS[row["id"]]
        row["defaults"] = dict(meta["defaults"])
        row["negative_prompt"] = meta["negative_prompt"]
    return {
        "engine": "stable-diffusion.cpp",
        "engine_available": engine,
        "engine_error": None if engine else ENGINE_MISSING_MESSAGE,
        "models": rows,
        "busy": runtime.busy,
    }


def uninstall(root, model_id):
    if not valid_model_id(model_id):
        raise ImageGenError("Unknown image model.")
    if runtime.busy and runtime.loaded_model_id == model_id:
        raise ImageGenError("This model is generating an image right now. Try again when it finishes.")
    return downloads.uninstall(root, model_id)


def check_ready(root, model_id):
    if not valid_model_id(model_id):
        raise ImageGenError("Unknown image model.")
    if not engine_available():
        raise ImageGenError(ENGINE_MISSING_MESSAGE)
    if not is_installed(root, model_id):
        raise ImageGenError(f"The {IMAGE_MODELS[model_id]['label']} image model is not installed. "
                            "Install it in Settings → Image generation.")
    if runtime.busy:
        raise ImageGenError("Another image is already being generated. Wait for it to finish.")


# ---------------------------------------------------------------------------
# Request validation
# ---------------------------------------------------------------------------

def _number(value, cast, name):
    try:
        return cast(value)
    except (TypeError, ValueError):
        raise ImageGenError(f"{name} must be a number.") from None


def parse_options(model_id, data):
    """Validate a generation request against the model's defaults."""
    if not valid_model_id(model_id):
        raise ImageGenError("Unknown image model.")
    meta = IMAGE_MODELS[model_id]
    defaults = meta["defaults"]
    prompt = (data.get("prompt") or "").strip()
    if not prompt:
        raise ImageGenError("Describe the image you want to generate.")
    if len(prompt) > MAX_PROMPT:
        raise ImageGenError(f"The prompt is too long (max {MAX_PROMPT} characters).")
    negative = (data.get("negative_prompt") or "").strip()[:MAX_PROMPT]

    width = _number(data.get("width", defaults["width"]), int, "Width")
    height = _number(data.get("height", defaults["height"]), int, "Height")
    if width not in SIZES or height not in SIZES:
        raise ImageGenError(f"Width and height must be one of {', '.join(map(str, SIZES))} pixels.")
    steps = _number(data.get("steps", defaults["steps"]), int, "Steps")
    if not 1 <= steps <= MAX_STEPS:
        raise ImageGenError(f"Steps must be between 1 and {MAX_STEPS}.")
    cfg = _number(data.get("cfg_scale", defaults["cfg_scale"]), float, "Guidance")
    if not 1.0 <= cfg <= 20.0:
        raise ImageGenError("Guidance must be between 1 and 20.")
    sampler = data.get("sampler") or defaults["sampler"]
    if sampler not in SAMPLERS:
        raise ImageGenError("Unknown sampler.")
    seed = data.get("seed")
    if seed in (None, "", -1, "-1"):
        seed = secrets.randbelow(MAX_SEED)
    seed = _number(seed, int, "Seed")
    if not 0 <= seed <= MAX_SEED:
        raise ImageGenError(f"Seed must be between 0 and {MAX_SEED}.")
    return {
        "prompt": prompt,
        # A negative prompt only has an effect with guidance above 1.
        "negative_prompt": negative if cfg > 1.0 else "",
        "width": width,
        "height": height,
        "steps": steps,
        "cfg_scale": cfg,
        "sampler": sampler,
        "seed": seed,
        "low_memory": bool(data.get("low_memory")),
    }


# ---------------------------------------------------------------------------
# Generation
# ---------------------------------------------------------------------------

# "  |=====>     | 3/20 - 1.23s/it" (sampling) and "|####| 1/1 - 45MB/s" (loading)
_STEP_RE = re.compile(r"\|([=>#\- ]*)\|\s*(\d+)/(\d+)\s+-")
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def parse_step(text):
    """Return (stage, step, total) from one sd-cli progress update, or None."""
    clean = _ANSI_RE.sub("", text)
    matches = list(_STEP_RE.finditer(clean))
    if not matches:
        return None
    bar, step, total = matches[-1].groups()
    stage = "loading" if "#" in bar else "sampling"
    return stage, int(step), int(total)


class _Cancelled(Exception):
    pass


class _RunFailed(Exception):
    """sd-cli exited with an error (message is user-facing)."""


def _engine_error_text(lines, returncode):
    text = "\n".join(lines).lower()
    if "bad_alloc" in text or "out of memory" in text or "not enough space" in text \
            or "failed to allocate" in text or returncode in (-9, 137):
        return ("Not enough memory to generate this image. Try a smaller size, turn on Low memory mode, "
                "or use SDXS 512.")
    if "load model" in text and "failed" in text or "get sd version from file failed" in text:
        return "stable-diffusion.cpp could not load this model. Uninstall it and install it again."
    last = next((line for line in reversed(lines) if line.strip()), "")
    return f"stable-diffusion.cpp stopped with an error (exit code {returncode}). {last[:200]}".strip()


class SdRuntime:
    """Runs one sd-cli generation at a time and can stop it."""

    def __init__(self):
        self._lock = threading.Lock()
        self._work = threading.Lock()
        self._proc = None
        self._cancel = threading.Event()
        self.loaded_model_id = None
        self.busy = False

    def cancel(self):
        with self._lock:
            if not self.busy:
                return False
            self._cancel.set()
            proc = self._proc
        engines.stop(proc)
        return True

    def command(self, binary, model_file, options, output, cpu_only=False, info=None):
        info = engines.build_info(binary) if info is None else info
        gpu_build = info.get("backend") in engines.GPU_BACKENDS
        args = [binary, "-m", model_file, "-p", options["prompt"],
                "-W", str(options["width"]), "-H", str(options["height"]),
                "--steps", str(options["steps"]), "--cfg-scale", f"{options['cfg_scale']:g}",
                "--sampling-method", options["sampler"], "--seed", str(options["seed"]),
                "-t", str(engines.cpu_threads()), "-o", output]
        if options["negative_prompt"]:
            args += ["-n", options["negative_prompt"]]
        if gpu_build and cpu_only:
            # A GPU build still has the CPU backend; this keeps everything on it.
            args += ["--backend", "cpu"]
        if options["low_memory"]:
            # Decode the image in tiles: slower, but much less peak RAM/VRAM.
            args.append("--vae-tiling")
            if gpu_build and not cpu_only:
                # Keep weights in RAM and move them to VRAM only while needed.
                args.append("--offload-to-cpu")
        return args

    def _run(self, args, steps, state):
        """Run one sd-cli process, yielding progress; raise _RunFailed on error."""
        proc = engines.popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        with self._lock:
            self._proc = proc
        try:
            if self._cancel.is_set():
                engines.stop(proc)
            events = queue.Queue()
            tail = []

            def read_output():
                buffer = b""
                while True:
                    chunk = proc.stdout.read1(4096) if hasattr(proc.stdout, "read1") else proc.stdout.read(4096)
                    if not chunk:
                        break
                    buffer += chunk
                    # Progress lines end in "\r", log lines in "\n".
                    parts = re.split(rb"[\r\n]", buffer)
                    buffer = parts.pop()
                    for part in parts:
                        line = part.decode("utf-8", "replace")
                        step = parse_step(line)
                        if step:
                            events.put(step)
                        elif line.strip():
                            if "sample completed" in line or "vae_decode" in line and "start" in line:
                                events.put(("decoding", 0, 0))
                            tail.append(_ANSI_RE.sub("", line).strip())
                            del tail[:-40]
                if buffer.strip():
                    tail.append(buffer.decode("utf-8", "replace").strip())
                events.put(None)

            reader = threading.Thread(target=read_output, daemon=True)
            reader.start()
            last = None
            sampling_done = False
            while True:
                try:
                    item = events.get(timeout=0.5)
                except queue.Empty:
                    if self._cancel.is_set():
                        engines.stop(proc)
                    continue
                if item is None:
                    break
                stage, step, total = item
                if stage in ("sampling", "decoding"):
                    state["started"] = True
                if stage == "decoding" and not total:
                    sampling_done = True
                elif stage == "sampling":
                    if sampling_done:
                        stage = "decoding"  # a later bar is the tiled VAE decode
                    elif step >= total:
                        sampling_done = True
                if (stage, step, total) != last:
                    last = (stage, step, total)
                    yield "progress", {"stage": stage, "step": step, "total": total}
            proc.wait()
            reader.join(timeout=2)
            if self._cancel.is_set():
                raise _Cancelled()
            if proc.returncode != 0:
                raise _RunFailed(_engine_error_text(tail, proc.returncode))
        finally:
            engines.stop(proc)
            try:
                proc.stdout.close()
            except Exception:
                pass
            with self._lock:
                self._proc = None

    def generate(self, root, model_id, options, output_dir, before_load=None, use_gpu=True):
        """Yield ("device", {...}), ("progress", {...}) events and finally ("image", record)."""
        check_ready(root, model_id)
        if not self._work.acquire(blocking=False):
            raise ImageGenError("Another image is already being generated. Wait for it to finish.")
        workdir = tempfile.mkdtemp(prefix="ultron-image-work-")
        with self._lock:
            self.busy = True
            self.loaded_model_id = model_id
            self._cancel.clear()
        started = time.time()
        try:
            binary = engine_path()
            if not binary:
                raise ImageGenError(ENGINE_MISSING_MESSAGE)
            if before_load is not None:
                before_load()
            info = engines.build_info(binary)
            device = device_status(binary, use_gpu, info)
            output = os.path.join(workdir, "image.png")
            yield "device", device
            yield "progress", {"stage": "loading", "step": 0, "total": options["steps"]}
            cpu_only = not device["gpu"]
            while True:
                state = {"started": False}
                args = self.command(binary, model_path(root, model_id), options, output,
                                    cpu_only=cpu_only, info=info)
                try:
                    yield from self._run(args, options["steps"], state)
                    break
                except _RunFailed as error:
                    # A GPU that fails before sampling (drivers, VRAM) gets one
                    # retry on the CPU with the same settings and seed.
                    if not cpu_only and not state["started"] and not self._cancel.is_set():
                        cpu_only = True
                        device = dict(device_status(binary, False, info), fallback=str(error))
                        yield "device", device
                        yield "progress", {"stage": "loading", "step": 0, "total": options["steps"]}
                        continue
                    raise ImageGenError(str(error)) from None
            if not os.path.isfile(output) or os.path.getsize(output) == 0:
                raise ImageGenError("stable-diffusion.cpp finished without writing an image.")
            yield "progress", {"stage": "saving", "step": options["steps"], "total": options["steps"]}
            record = save_image(output_dir, output, model_id, options, time.time() - started,
                                device=device["label"])
            yield "image", record
        except _Cancelled:
            raise ImageGenError("Image generation cancelled.")
        finally:
            with self._lock:
                self._proc = None
                self.busy = False
                self.loaded_model_id = None
            shutil.rmtree(workdir, ignore_errors=True)
            self._work.release()


def device_status(binary=None, use_gpu=True, info=None):
    """How the Image tab will run: {"gpu", "backend", "label", "detail"}."""
    binary = engine_path() if binary is None else binary
    info = engines.build_info(binary) if info is None else info
    backend = info.get("backend") or ""
    gpus = engines.gpu_devices(info)
    name = engines.GPU_BACKENDS.get(backend)
    if name and use_gpu:
        gpu_name = gpus[0].get("description") if gpus else ""
        if gpu_name in ("", "unknown"):
            gpu_name = ""
        label = f"GPU · {name}"
        detail = f"GPU with {name}" + (f": {gpu_name}." if gpu_name else ".")
        return {"gpu": True, "backend": backend, "label": label, "detail": detail}
    if name:
        detail = f"CPU only (GPU turned off in Settings). The installed engine supports {name}."
    elif not binary:
        detail = "stable-diffusion.cpp is not installed."
    elif backend == "cpu":
        detail = ("CPU. The installed engine is the CPU build. If this computer has a GPU, "
                  "rerun ./scripts/install-engines.sh to get a GPU build.")
    else:
        detail = "Chosen by your own sd-cli build (not installed by ULTRON)."
    return {"gpu": False, "backend": backend or "unknown", "label": "CPU" if backend or not binary else "Auto",
            "detail": detail}


runtime = SdRuntime()


# ---------------------------------------------------------------------------
# Gallery
# ---------------------------------------------------------------------------

def _new_image_id():
    return time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(4)


def valid_image_id(image_id):
    return isinstance(image_id, str) and bool(IMAGE_ID_RE.match(image_id))


def image_file(output_dir, image_id):
    return os.path.join(output_dir, f"{image_id}.png")


def save_image(output_dir, source, model_id, options, seconds, device=None):
    os.makedirs(output_dir, exist_ok=True)
    image_id = _new_image_id()
    shutil.move(source, image_file(output_dir, image_id))
    record = {
        "id": image_id,
        "model": model_id,
        "model_label": IMAGE_MODELS[model_id]["label"],
        "prompt": options["prompt"],
        "negative_prompt": options["negative_prompt"],
        "width": options["width"],
        "height": options["height"],
        "steps": options["steps"],
        "cfg_scale": options["cfg_scale"],
        "sampler": options["sampler"],
        "seed": options["seed"],
        "seconds": round(seconds, 1),
        "device": device,
        "created_at": time.time(),
    }
    with open(os.path.join(output_dir, f"{image_id}.json"), "w", encoding="utf-8") as handle:
        json.dump(record, handle, ensure_ascii=False)
    return record


def list_images(output_dir, limit=200):
    try:
        names = os.listdir(output_dir)
    except OSError:
        return []
    records = []
    for name in sorted(names, reverse=True):
        if not name.endswith(".json"):
            continue
        image_id = name[:-5]
        if not valid_image_id(image_id) or not os.path.isfile(image_file(output_dir, image_id)):
            continue
        try:
            with open(os.path.join(output_dir, name), encoding="utf-8") as handle:
                record = json.load(handle)
        except (OSError, ValueError):
            continue
        if isinstance(record, dict):
            record["id"] = image_id
            records.append(record)
        if len(records) >= limit:
            break
    return records


def delete_image(output_dir, image_id):
    if not valid_image_id(image_id):
        return False
    removed = False
    for path in (image_file(output_dir, image_id), os.path.join(output_dir, f"{image_id}.json")):
        try:
            os.unlink(path)
            removed = True
        except FileNotFoundError:
            pass
    return removed
