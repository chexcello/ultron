# ULTRON

ULTRON is a local AI workspace for chat, research, vision, audio transcription, image generation, writing, planning, and notes. It runs models locally via [Ollama](https://ollama.com), [faster-whisper](https://github.com/SYSTRAN/faster-whisper), and [stable-diffusion.cpp](https://github.com/leejet/stable-diffusion.cpp), storing all workspace data in a local SQLite database.

## Features

- **One AI model:** A single Qwen3.5 model handles Chat, Vision, and OCR, so all three share one loaded copy. Pick 2B, 4B, or 9B in Settings to match your computer.
- **Chat:** Talk to the local AI model, search your workspace, and manage saved ULTRON data. Optional DuckDuckGo web search is available for current information.
- **Deep Research:** Search the web, read sources, and save cited Markdown reports to the research library.
- **Vision:** Upload, drop, or paste an image (with zoom and full-screen view) and ask questions about it. Includes one-click actions to describe, extract text, explain charts or screenshots, summarize, write alt text, or spot issues. Large images resize automatically, and conversations can be saved to Documents.
- **Audio:** Play recordings with a waveform, skip, and speed controls, and transcribe speech locally in its original language with timestamped lines. Click any line to jump to that moment, search the transcript, export as TXT, SRT, or VTT, or save to Documents.
- **Image Gen:** Generate images locally from text prompts with live step-by-step progress, cancel support, prompt/seed reuse, and a local gallery.
- **Documents:** Write and edit documents, import text/Word/PDF files, and extract text from images and scanned PDFs (up to 20 pages) via OCR.
- **Notes, Calendar, Tasks, and Projects:** Organize everyday work in one place and ask chat to search or update it.
- **Memory and Evolution:** Review saved facts and preferences, and manage reusable approaches learned from successful tasks.
- **`ultron-agent`:** A terminal coding agent that inspects and edits files, checks Git state, and runs commands (with confirmation) inside a project directory.

---

## Quick start

1. **Install [Ollama](https://ollama.com/download)** and pull the recommended AI model, Qwen3.5 2B (you can also install it later from **Settings → AI engine**):
   ```bash
   ollama pull qwen3.5:2b
   ```
2. **Install ULTRON** (Linux / macOS):
   ```bash
   curl -fsSL https://raw.githubusercontent.com/chexcello/ultron/main/install.sh | bash
   ```
3. **Launch ULTRON** in a new terminal:
   ```bash
   ultron
   ```
4. Open <http://localhost:5000> in your browser.
5. *(Optional)* Install a larger AI model in **Settings → AI engine**, a Whisper model in **Settings → Audio transcription**, and an image model in **Settings → Image generation**. Nothing downloads until you click **Install**.

---

## Requirements & installation

- **Python** 3.10 or newer
- **Ollama** installed and running locally (on Linux and macOS, ULTRON's launch scripts start `ollama serve` automatically if Ollama is installed and not already running)
- **Optional (Image Gen tab):** `stable-diffusion.cpp` (`sd-cli`), installed automatically by `install.sh` (building from source requires `git`, `cmake`, and a C++ compiler)

### Installing via `install.sh` (recommended)

```bash
curl -fsSL https://raw.githubusercontent.com/chexcello/ultron/main/install.sh | bash
```

This clones ULTRON into `~/ultron`, installs the local image engine (pass `ULTRON_SKIP_ENGINES=1` to skip), and adds `ultron` and `ultron-agent` to your Bash, Zsh, or Fish shell config. Open a new terminal or source your shell config afterward.

### Running from a git clone

```bash
./scripts/install-engines.sh   # optional: installs sd-cli for the Image Gen tab
./run.sh                       # creates .venv, installs dependencies, starts ULTRON
```

---

## Models & engines

### AI model (Chat, Vision, OCR)

ULTRON uses one Ollama model for Chat, the Vision tab, and OCR of images and scanned PDFs. The default is **Qwen3.5 2B**; choose another size in **Settings → AI engine → AI model** and all three features switch together. Because every feature uses the same model and the same settings, Ollama keeps just one copy in memory, and switching between Chat, Vision, and document import doesn't reload it.

| Model | Tier | Download | Memory guide | Install command |
| --- | --- | --- | --- | --- |
| **Qwen3.5 2B** (recommended) | Most computers | ~2.7 GB | 8 GB RAM | `ollama pull qwen3.5:2b` |
| **Qwen3.5 4B** | Stronger hardware | ~3.3 GB | 16 GB RAM | `ollama pull qwen3.5:4b` |
| **Qwen3.5 9B** | High-end hardware | ~6.6 GB | 32 GB RAM or a GPU with 8 GB+ VRAM | `ollama pull qwen3.5:9b` |

Download sizes are from the [Ollama library](https://ollama.com/library/qwen3.5/tags). Memory figures are a rough guide for the default 8K context, not measurements; larger context sizes need more. All three read text and images.

- **Install and remove** each model from **Settings → AI engine**, with download progress. ULTRON never downloads a model or changes your choice on its own.
- **Switching models** frees the previous one from memory when you save.
- **Any Ollama model** that's installed can be picked too. If it can't read images, Vision and OCR say so and ask you to pick a Qwen3.5 model.
- **Large images** are scaled down to at most 1568 px on the long side before they reach the model, which saves memory and time. Image requests run one at a time so several large images don't compete for memory; chat isn't held up behind them.
- **Existing conversations** continue with the AI model selected in Settings.

**Upgrading from an earlier version:** your saved chat model stays selected. If you had picked separate OCR or Vision models, they keep working, and **Settings → AI engine** offers to switch them to the AI model so only one model needs to be loaded. The old MiniCPM models aren't needed after that and can be removed with `ollama rm MODEL_NAME`.

### Local image engine (`stable-diffusion.cpp`)

The Image Gen tab uses [stable-diffusion.cpp](https://github.com/leejet/stable-diffusion.cpp) (`sd-cli`) rather than Ollama. On Linux x86_64 and Apple Silicon Macs, `scripts/install-engines.sh` downloads an official prebuilt release (verified by SHA-256) and tests that it runs and detects a GPU before keeping it:

| System / GPU | Backend selected | Notes |
| --- | --- | --- |
| Any GPU with a Vulkan driver (NVIDIA, AMD, Intel) | **Vulkan** | ~40 MB download; preferred default for all Vulkan-capable GPUs |
| AMD GPU with ROCm | **ROCm** | Tried if Vulkan is unavailable |
| Apple Silicon Mac | **Metal** | Standard macOS ARM64 build |
| No usable GPU | **CPU** | Automatic fallback (SSE4.2+) |

Set `ULTRON_SD_BACKEND=vulkan|rocm|cpu` to force a specific backend, or `ULTRON_SD_FROM_SOURCE=1` to build from source (note: source builds can take 20+ minutes on older machines). The binary and `build-info.json` are placed in `instance/engines/stable-diffusion.cpp/`. ULTRON also detects `sd-cli` on `PATH` or at `ULTRON_SD_CLI`.

### Image generation models

Install GGUF models from **Settings → Image generation** (stored in `instance/models/image/` and verified by SHA-256):

| Model | Download | Notes |
| --- | --- | --- |
| **SDXS 512 (Q8_0)** | ~651 MB | Default. 1 step at 512×512; fastest option for low-end PCs. |
| **SD-Turbo (Q8_0)** | ~1.9 GB | Better detail in ~4 steps; needs ~3 GB free RAM. |
| **Stable Diffusion 1.5 (Q4_0)** | ~1.5 GB | Classic SD 1.5 with negative prompts; slow on CPU (20 steps). |

*Note: SDXS and SD-Turbo are distilled for guidance `1` and ignore negative prompts. `sd-cli` loads a model only during generation and frees memory immediately afterward.*

### Audio transcription models (`faster-whisper`)

Whisper models download from Hugging Face into `instance/models/audio/` when you click **Install** in **Settings → Audio transcription** (interrupted downloads resume automatically):

| Model | Download | Notes |
| --- | --- | --- |
| **Tiny** | ~75 MB | Fastest, least accurate. |
| **Base** | ~145 MB | Default. Recommended for 8 GB RAM and CPU-only machines. |
| **Small** | ~485 MB | More accurate; noticeably slower on older CPUs. |
| **Medium** | ~1.5 GB | Slow on CPU; needs several GB of free RAM. |
| **Large (v3)** | ~3.1 GB | Very slow on CPU; best on strong hardware. |

Transcription runs on CPU with `INT8` by default (or on an NVIDIA GPU with `FLOAT16` if CUDA 12 cuBLAS/cuDNN libraries are already installed). The Whisper model unloads immediately after each transcription by default; set `ULTRON_AUDIO_KEEP_ALIVE` (seconds) to keep it loaded for reuse. The AI model stays loaded; only separate OCR/Vision models from an older setup are released before Whisper loads.

### GPU acceleration

**Settings → GPU acceleration** controls GPU usage for image generation with two options:
- **Automatic** (default): Uses the available GPU backend (Vulkan, ROCm, or Metal) and shows the active device.
- **Off**: Keeps image generation on the CPU.

If GPU inference fails (missing drivers/libraries or insufficient VRAM), image generation automatically retries on CPU with the same settings. You can also enable **Low memory mode** in the **Image Gen** tab to offload weights to CPU RAM and decode images in tiles. Chat, OCR, and Vision run in Ollama, which uses your GPU automatically, and Audio transcription runs on CPU (`INT8`) by default.

---

## Using ULTRON

- **Web app:** Run `ultron` (or `./run.sh` from a clone) and open <http://localhost:5000>.
  - **Documents & OCR:** Click **IMPORT** in **Documents** (or use the paperclip button in **Chat**) to import text files, Word documents, PDFs, or PNG/JPG/WebP images. Scanned PDFs (up to 20 pages) and images are transcribed via OCR.
  - **Audio:** Open **Audio**, select a recording (MP3, WAV, M4A, AAC, OGG, OPUS, FLAC, WebM, MP4, etc., up to 512 MB), choose a model, and click **Transcribe**.
  - **Image Gen:** Open **Image Gen**, enter a prompt, and press `Ctrl+Enter` or click **Generate**. Use **Advanced settings** for size (`256`–`768`), steps, guidance, sampler, seed (`-1` for random), and **Low memory mode**.
- **Terminal coding agent (`ultron-agent`):**
  ```bash
  cd path/to/your/project
  ultron-agent
  ```
  Useful slash commands: `/help`, `/tools`, `/models`, `/model NAME`, `/cwd PATH`, `/undo`, `/status`, `/context 16k` (or `32k`), `/clear`, and `/think on|off`.

---

## Environment variables

| Variable | Description | Default |
| --- | --- | --- |
| `ULTRON_HOST` | Host interface for the web app | `127.0.0.1` |
| `ULTRON_PORT` | Port for the web app | `5000` |
| `ULTRON_SD_BACKEND` | Image engine backend for `install-engines.sh` (`auto`, `vulkan`, `rocm`, `cpu`) | `auto` |
| `ULTRON_SD_FROM_SOURCE` | Set to `1` to build `stable-diffusion.cpp` from source | `0` |
| `ULTRON_SD_CLI` | Path to a custom `sd-cli` binary | Auto-detected |
| `ULTRON_ENGINES_DIR` | Directory where engines are installed | `instance/engines` |
| `ULTRON_IMAGE_MODELS_DIR` | Directory for image generation models | `instance/models/image` |
| `ULTRON_IMAGES_DIR` | Directory for generated images | `instance/images` |
| `ULTRON_ENGINE_THREADS` | CPU threads for image generation | Up to `4` |
| `ULTRON_AUDIO_MODELS_DIR` | Directory for Whisper models | `instance/models/audio` |
| `ULTRON_AUDIO_KEEP_ALIVE` | Seconds to keep Whisper loaded after transcription (`0` unloads immediately) | `0` |
| `ULTRON_AUDIO_DEVICE` | Override Whisper device (e.g. `cpu`, `cuda`) | Auto |
| `ULTRON_AUDIO_COMPUTE_TYPE` | Override Whisper compute type (e.g. `int8`, `float16`) | Auto |
| `ULTRON_MODEL` | Initial model for `ultron-agent` | Settings default |
| `ULTRON_OLLAMA_URL` | Ollama server URL for `ultron-agent` | `http://localhost:11434` |
| `ULTRON_REQUEST_TIMEOUT` | Request timeout in seconds for `ultron-agent` | `600` |
| `ULTRON_KEEP_ALIVE` | How long Ollama keeps the agent model loaded | `30m` |

---

## Local data & privacy

- The web app is available locally at <http://localhost:5000> (bound to `127.0.0.1:5000`) and stores workspace data in `instance/ultron.db`.
- Chat, OCR, and vision run through your configured Ollama instance.
- Web search (optional) sends search queries to DuckDuckGo.
- Audio and image models run locally; network access is used only when installing models (Hugging Face) or downloading the image engine.
- The web assistant only accesses ULTRON's workspace data—arbitrary filesystem access, shell commands, and Git operations are limited to `ultron-agent`.

---

## Troubleshooting

- **Ollama connection failed:** Ensure Ollama is running and check the URL in **Settings → AI engine** (default `http://localhost:11434`).
- **Model not found:** Install the model in Settings or run `ollama pull MODEL_NAME`.
- **OCR or Vision says the model can't read images:** Pick a Qwen3.5 model as the AI model in **Settings → AI engine**.
- **Ollama runs out of memory:** Pick a smaller AI model (Qwen3.5 2B), lower the context size, or close other apps.
- **Audio tab says `faster-whisper` is not installed:** Restart with `./run.sh` or run `.venv/bin/pip install -r requirements.txt`.
- **Audio model download failed:** Check your connection and click **Install** again to resume.
- **Audio file could not be read:** Convert the file to MP3 or WAV and retry.
- **Image Gen tab says `stable-diffusion.cpp` is not installed:** Run `./scripts/install-engines.sh` from the ULTRON directory and restart ULTRON.
- **Out of memory during image generation:** Enable **Low memory mode**, lower the image size, use **SDXS 512**, or close memory-heavy apps.
- **`ultron-agent` stops partway through a long task:** Increase context with `/context 16k` or `/context 32k`, run `/clear` for a fresh session, or increase `ULTRON_REQUEST_TIMEOUT`.
- **Python dependencies changed:** Restart via `run.sh` or `run-agent.sh` to update `.venv`.

## License

See [LICENSE](LICENSE) for license terms.
