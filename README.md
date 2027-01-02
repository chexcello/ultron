# ULTRON

ULTRON is a local AI workspace for chat, research, vision, audio transcription, image generation, writing, planning, and notes. It runs models locally via [Ollama](https://ollama.com), [faster-whisper](https://github.com/SYSTRAN/faster-whisper), and [stable-diffusion.cpp](https://github.com/leejet/stable-diffusion.cpp), storing all workspace data in a local SQLite database.

## Features

- **One main AI model:** A single main AI model handles Chat, reasoning, tool calling, and Vision. Pick `qwen3.5:2b`, `qwen3.5:4b`, or `qwen3.5:9b` in Settings to match your computer.
- **Dedicated OCR:** `openbmb/minicpm-ocr1.0` runs OCR for screenshots, photos, documents, tables, and scanned PDFs independently of the main AI model. It loads only when OCR is requested.
- **Lightweight tool router:** `qwen3.5:0.8b` chooses workspace tools in the web app and agent tools in `ultron-agent`, extracts validated arguments, and returns compact JSON. Ordinary conversation skips it. If it is not installed, the main model keeps handling tool calls.
- **Home:** Start with a quick prompt, and see recent documents, today's schedule, and recent chats.
- **Chat:** Talk to the local AI model, search your workspace, and manage saved ULTRON data. Workspace changes are only confirmed from successful backend results, not from the model's wording. Optional DuckDuckGo web search is available for current information.
- **Deep Research:** Search and read web sources concurrently, stream a cited report, then build a standalone HTML website from the saved research. Reopen reports and sites, open the finished website, edit its HTML, or export it alongside Markdown and DOCX report formats. If website generation fails, the verified report remains saved and the site can be built again. See the [Deep Research guide](docs/deep-research.md) for workflow details and current limits.
- **Scheduled Tasks:** Create one-time or recurring background work in chat or the Tasks dashboard. A persistent SQLite scheduler supports daily, weekly, monthly, and interval schedules, IANA timezones (default `Asia/Jakarta`), missed-run recovery, retries, cancellation, progress, execution history, and completion/failure notifications. Results stay in task history and the notification center; clicking a desktop notification opens that specific summary in ULTRON. Web research results include citations. See the [Tasks and automation guide](docs/tasks-automation.md) for supported schedules and execution limits.
- **Vision:** Upload, drop, or paste an image (with zoom and full-screen view) and ask questions about it. Includes one-click actions to describe, extract text, explain charts or screenshots, summarize, write alt text, or spot issues. Large images resize automatically, and conversations can be saved to Documents.
- **Audio:** Play recordings with a waveform, skip, and speed controls, and transcribe speech locally in its original language with timestamped lines. Click any line to jump to that moment, search the transcript, export as TXT, SRT, or VTT, or save to Documents.
- **Image Gen:** Generate images locally from text prompts with live step-by-step progress, cancel support, prompt/seed reuse, and a local gallery.
- **Document Editor:** Write and edit documents, import text, Word, and PDF files, preview or export your work, and extract text from images and scanned PDFs (up to 20 pages) via OCR.
- **Library:** Search notes, documents, conversations, Deep Research reports, calendar events, tasks, projects, and memories in one place.
- **Notes and Calendar:** Capture quick notes with labels, color, and pinning, and plan events by month, week, or day. Manual checklist tasks and projects remain manageable through Chat and Library.
- **Memory and Evolution:** Review saved facts and preferences. Evolution analyzes local evidence in the background, proposes improvements for review, applies approved safe changes, verifies them, and keeps rollback history. Code changes stay manual.
- **`ultron-agent`:** A terminal coding agent that inspects and edits files, checks Git state, and runs commands (with confirmation) inside a project directory.

---

## Quick start

1. **Install [Ollama](https://ollama.com/download)** and pull the recommended main AI model, `qwen3.5:2b` (you can also install it later from **Settings → AI engine**):
   ```bash
   ollama pull qwen3.5:2b
   ```
   For OCR, also pull the dedicated OCR model (you can also install it later from **Settings → OCR model**):
   ```bash
   ollama pull openbmb/minicpm-ocr1.0
   ```
   For faster and more reliable tool selection, also install the optional tool router (or click **Install** in **Settings → Tool router**):
   ```bash
   ollama pull qwen3.5:0.8b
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
5. *(Optional)* Install another main AI model in **Settings → AI engine**, the dedicated OCR model in **Settings → OCR model**, a Whisper model in **Settings → Audio transcription**, and an image model in **Settings → Image generation**. Nothing downloads until you click **Install**.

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

### Main AI model (Chat and Vision)

ULTRON uses one main Ollama model for Chat, reasoning, tool calling, and visual understanding in the Vision tab. The default is `qwen3.5:2b`. Choose another size in **Settings → AI engine → AI model** and Chat and Vision switch together. Because both use the same model and settings, Ollama keeps one copy in memory; selecting an image starts a background warm-up if the model is not resident yet.

| Official Ollama identifier | Recommendation |
| --- | --- |
| `qwen3.5:2b` | Everyday computers, recommended default |
| `qwen3.5:4b` | Stronger hardware |
| `qwen3.5:9b` | High-end hardware |

| Official Ollama identifier | Download guide | Memory guide | Install command |
| --- | --- | --- | --- |
| `qwen3.5:2b` | ~2.7 GB | 8 GB RAM | `ollama pull qwen3.5:2b` |
| `qwen3.5:4b` | ~3.3 GB | 16 GB RAM | `ollama pull qwen3.5:4b` |
| `qwen3.5:9b` | ~6.6 GB | 32 GB RAM or a GPU with 8 GB+ VRAM | `ollama pull qwen3.5:9b` |

Download sizes are from the [Ollama library](https://ollama.com/library/qwen3.5/tags). Memory figures are a rough guide for the default 16K context, not measurements; larger context sizes need more. All three read text and images.

### Dedicated OCR model

OCR for image and scanned-PDF imports uses its own Ollama model, separate from the main AI model. Selecting an image starts warming the OCR model while the file uploads; it remains loaded for five minutes for reuse. OCR keeps working when you switch the main model, and choosing a different main AI model never changes OCR.

| Official Ollama identifier | Purpose |
| --- | --- |
| `openbmb/minicpm-ocr1.0` | Dedicated OCR and text extraction |

- **What it handles:** screenshot text, photograph text, scanned documents, PDF page images, tables and structured documents, forms, chart labels, and small text where the image quality allows.
- **Resources:** about 1.4 GB download and a 16K context window. It runs on the CPU or a GPU through Ollama and stays loaded for a short time after OCR so repeated requests (for example PDF pages) reuse it. Audio and image generation unload it when they need the memory.
- **Download and manage:** install or remove `openbmb/minicpm-ocr1.0` in **Settings → OCR model**, with download progress. Nothing downloads until you click **Install**.

### Dedicated tool router

The tool router uses `qwen3.5:0.8b`, separate from the main AI model. It only decides whether tools are needed, which available tools to use, and their arguments as compact JSON. It never writes the user-facing answer and never runs a tool by itself. Both the web app and `ultron-agent` share the same routing and validation layer, but keep separate tool lists: the web app offers Notes, Calendar, Tasks, Documents, library, memory, settings, Evolution, and web tools; `ultron-agent` offers file, Git, process, system, project, and web tools.

| Official Ollama identifier | Purpose | Install command |
| --- | --- | --- |
| `qwen3.5:0.8b` | Dedicated tool routing | `ollama pull qwen3.5:0.8b` |

- **When it runs:** only when a request may need a tool. Ordinary conversation, explanations, arithmetic, and general questions skip it with a cheap local check and no model call. Repeated unchanged requests reuse the cached route decision, and identical concurrent requests share one router call.
- **Routing speed:** each request sends only the tool definitions relevant to its domain and action, using a compact prompt with a 2048-token context, reasoning disabled, and a small JSON schema that limits tool names to the available set. Tool schemas and compact candidate lists are cached. The router keeps a 30-minute keep-alive so repeated requests reuse the loaded model instead of reloading it; a cold load only happens the first time it is needed after that window or server restart.
- **Shared execution engine:** every web workspace tool, including scheduled-task tools, runs through one engine with allow-list checks, argument validation, record resolution, transaction handling, read-only lock retries, atomic file writes, and clear errors. See `docs/workspace-actions.md`.
- **Validation and fallback:** tool names and arguments are checked against the current environment before anything runs. The router must reference an existing record by title, target, or query instead of inventing ids or paths, and ungrounded optional arguments are removed. Invalid or unavailable tools are rejected, missing details ask a short clarification, dependent calls stop when an earlier call fails, read-only calls retry once on a temporary error, and duplicate changes are not executed twice. Its timeout or invalid output returns to the existing main-model tool path; if the model is missing, the main model keeps handling tool calls with no automatic switch or download.
- **Main model and streaming:** a routed read result is passed to the main model, which writes the answer with normal incremental streaming. In the web app, a successful routed workspace change returns its verified action summary without an extra main-model call. In `ultron-agent`, the normal confirmation prompts for destructive or sensitive actions remain unchanged.
- **Download and manage:** install or remove `qwen3.5:0.8b` in **Settings → Tool router**. Nothing downloads until you click **Install**. There is no separate router provider or model selector; the router identifier is fixed.

### Model management

- **Install and remove** each main model from **Settings → AI engine**, with download progress. ULTRON never downloads a model or changes your choice on its own.
- **Switching main models** frees the previous one from memory when you save. Vision uses the new main model; OCR keeps using `openbmb/minicpm-ocr1.0`.
- **Any Ollama model** that is installed can be picked as the main model too. If it can't read images, Vision says so and asks you to pick a main model that reads images, for example `qwen3.5:2b`.
- **OCR independence:** if the main AI model does not read images, Vision reports that problem while OCR still uses `openbmb/minicpm-ocr1.0`.
- **Router independence:** the tool router is optional and separate from the main model. Uninstalling it never removes the main model or OCR model; if it is absent, tool calls fall back to the main model.
- **Large images** are scaled down to at most 1568 px on the long side before they reach the model, which saves memory and time. Image requests run one at a time so several large images don't compete for memory; chat is not held up behind them.
- **Existing conversations** continue with the main AI model selected in Settings.

**Upgrading from an earlier version:** your saved main model stays selected, including old MiniCPM or custom choices; choose `qwen3.5:2b`, `qwen3.5:4b`, or `qwen3.5:9b` in **Settings → AI engine** to move to the recommended lineup. The previous fixed OCR default is migrated to `openbmb/minicpm-ocr1.0`; any other valid OCR model you saved is kept as your explicit choice. Install the default once in **Settings → OCR model** (or run `ollama pull openbmb/minicpm-ocr1.0`). The tool router is optional: install `qwen3.5:0.8b` in **Settings → Tool router** (or run `ollama pull qwen3.5:0.8b`) to enable fastest routing, or leave it absent to keep using main-model tool calling. Any legacy separate Vision model setting is cleared because Vision now uses the main AI model. Old model files on disk, conversations, documents, and settings are not deleted; remove old models you no longer need with `ollama rm MODEL_NAME`.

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

Transcription runs on CPU with `INT8` by default (or on an NVIDIA GPU with `FLOAT16` if CUDA 12 cuBLAS/cuDNN libraries are already installed). Tiny and base Whisper models stay loaded for 60 seconds after transcription by default; larger models unload immediately to limit memory use. Set `ULTRON_AUDIO_KEEP_ALIVE` (seconds) to override this policy (`0` unloads every model immediately). The main AI model stays loaded; specialist OCR/vision models are released before each Whisper transcription and reload on demand later.

### GPU acceleration

**Settings → GPU acceleration** controls GPU usage for image generation with two options:
- **Automatic** (default): Uses the available GPU backend (Vulkan, ROCm, or Metal) and shows the active device.
- **Off**: Keeps image generation on the CPU.

If GPU inference fails (missing drivers/libraries or insufficient VRAM), image generation automatically retries on CPU with the same settings. You can also enable **Low memory mode** in the **Image Gen** tab to offload weights to CPU RAM and decode images in tiles. The main AI model and `openbmb/minicpm-ocr1.0` run in Ollama, which uses your GPU automatically, and Audio transcription runs on CPU (`INT8`) by default.

---

## Using ULTRON

- **Web app:** Run `ultron` (or `./run.sh` from a clone) and open <http://localhost:5000>. The sidebar includes **Tasks** for scheduled automations, alongside **Home**, **Chat**, **Deep Research**, **Vision**, **Audio**, **Image Gen**, **Document Editor**, **Library**, **Notes**, **Calendar**, **Memory**, **Evolution**, and **Settings**. Projects remain manageable through Chat and Library.
  - **Documents & OCR:** Click **IMPORT** in **Document Editor** (or use the paperclip button in **Chat**) to import text files, Word documents, PDFs, or PNG/JPG/WebP images. Scanned PDFs (up to 20 pages) and images are transcribed via OCR with `openbmb/minicpm-ocr1.0`.
  - **Audio:** Open **Audio**, select a recording (MP3, WAV, M4A, AAC, OGG, OPUS, FLAC, WebM, MP4, etc., up to 512 MB), choose a model, and click **Transcribe**.
  - **Image Gen:** Open **Image Gen**, enter a prompt, and press `Ctrl+Enter` or click **Generate**. Use **Advanced settings** for size (`256`–`768`), steps, guidance, sampler, seed (`-1` for random), and **Low memory mode**.
  - **Tasks:** Create a task in the dashboard or ask in chat, for example: “Every morning at 7 AM, research AI news and prepare a briefing.” Review progress and results in **Tasks** or open their summaries from the notification center. Scheduled runs do not depend on a browser tab; see the [automation guide](docs/tasks-automation.md) for management phrases, retries, timezones, and safety boundaries.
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
| `ULTRON_AUDIO_KEEP_ALIVE` | Seconds to keep Whisper loaded (`0` unloads immediately); without an override, tiny/base use 60 seconds and larger models unload immediately | model-dependent |
| `ULTRON_AUDIO_DEVICE` | Override Whisper device (e.g. `cpu`, `cuda`) | Auto |
| `ULTRON_AUDIO_COMPUTE_TYPE` | Override Whisper compute type (e.g. `int8`, `float16`) | Auto |
| `ULTRON_MODEL` | Initial model for `ultron-agent` | Settings default |
| `ULTRON_OLLAMA_URL` | Ollama server URL for `ultron-agent` | `http://localhost:11434` |
| `ULTRON_REQUEST_TIMEOUT` | Request timeout in seconds for `ultron-agent` | `600` |
| `ULTRON_KEEP_ALIVE` | How long Ollama keeps the agent model loaded | `30m` |

---

## Local data & privacy

- The web app is available locally at <http://localhost:5000> (bound to `127.0.0.1:5000`) and stores workspace data in `instance/ultron.db`.
- Chat and Vision run through your main AI model in Ollama; OCR runs through `openbmb/minicpm-ocr1.0`.
- Web search (optional) sends search queries to DuckDuckGo.
- Audio and image models run locally; network access is used only when installing models (Hugging Face) or downloading the image engine.
- The web assistant only accesses ULTRON's workspace data—arbitrary filesystem access, shell commands, and Git operations are limited to `ultron-agent`.

---

## Troubleshooting

- **Ollama connection failed:** Ensure Ollama is running and check the URL in **Settings → AI engine** (default `http://localhost:11434`).
- **Model not found:** Install the model in Settings or run `ollama pull MODEL_NAME`.
- **Vision says the model can't read images:** Pick a main AI model that reads images, for example `qwen3.5:2b`, in **Settings → AI engine**.
- **OCR fails or `openbmb/minicpm-ocr1.0` is missing:** Install `openbmb/minicpm-ocr1.0` in **Settings → OCR model** or run `ollama pull openbmb/minicpm-ocr1.0`. OCR does not depend on the main AI model.
- **Ollama runs out of memory:** Pick a smaller main AI model (`qwen3.5:2b`), lower the context size, or close other apps.
- **Audio tab says `faster-whisper` is not installed:** Restart with `./run.sh` or run `.venv/bin/pip install -r requirements.txt`.
- **Audio model download failed:** Check your connection and click **Install** again to resume.
- **Audio file could not be read:** Convert the file to MP3 or WAV and retry.
- **Image Gen tab says `stable-diffusion.cpp` is not installed:** Run `./scripts/install-engines.sh` from the ULTRON directory and restart ULTRON.
- **Out of memory during image generation:** Enable **Low memory mode**, lower the image size, use **SDXS 512**, or close memory-heavy apps.
- **`ultron-agent` stops partway through a long task:** Increase context with `/context 16k` or `/context 32k`, run `/clear` for a fresh session, or increase `ULTRON_REQUEST_TIMEOUT`.
- **Python dependencies changed:** Restart via `run.sh` or `run-agent.sh` to update `.venv`.

## License

See [LICENSE](LICENSE) for license terms.
