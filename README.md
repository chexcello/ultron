# ULTRON

ULTRON is a local AI workspace for chat, research, market chart analysis, vision, audio transcription, image generation, writing, planning, and notes. It runs models via [Ollama](https://ollama.com), [faster-whisper](https://github.com/SYSTRAN/faster-whisper), and [stable-diffusion.cpp](https://github.com/leejet/stable-diffusion.cpp), storing workspace data in a local SQLite database.

## Features

- **Chat:** Talk to a local model, search your workspace, and manage saved ULTRON data. Optional DuckDuckGo web search is available for current information.
- **Deep Research:** Search the web, read sources, and save cited Markdown reports to the research library.
- **Vision:** Upload, drop, or paste an image (with zoom and full-screen view) and ask questions about it. Includes one-click actions to describe, extract text, explain charts or screenshots, summarize, write alt text, or spot issues. Large images resize automatically, and conversations can be saved to Documents.
- **Market Analysis:** Analyze up to five PNG, JPG, or WebP financial chart screenshots with local OCR, vision, and reasoning models. Review trends, market structure, visible patterns, competing bullish and bearish scenarios, uncertainty, approximate visual annotations, and saved history. Compare distinct, confidently matched timeframes. Optional OHLCV CSV files enable actual EMA, RSI, MACD, ATR, volume, swing, and price-zone calculations.
- **Audio:** Play recordings with a waveform, skip, and speed controls, and transcribe speech locally in its original language with timestamped lines. Click any line to jump to that moment, search the transcript, export as TXT, SRT, or VTT, or save to Documents.
- **Image Gen:** Generate images locally from text prompts with live step-by-step progress, cancel support, prompt/seed reuse, and a local gallery.
- **Documents:** Write and edit documents, import text/Word/PDF files, and extract text from images and scanned PDFs (up to 20 pages) via OCR.
- **Notes, Calendar, Tasks, and Projects:** Organize everyday work in one place and ask chat to search or update it.
- **Memory and Evolution:** Review saved facts and preferences, and manage reusable approaches learned from successful tasks.
- **`ultron-agent`:** A terminal coding agent that inspects and edits files, checks Git state, and runs commands (with confirmation) inside a project directory.

---

## Quick start

1. **Install [Ollama](https://ollama.com/download)** and pull a chat model (for example, the recommended `openbmb/minicpm5-2b`):
   ```bash
   ollama pull openbmb/minicpm5-2b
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
5. *(Optional)* Install OCR and Vision models in **Settings → AI engine**. For **Market Analysis**, install all three required models listed below. A Whisper model in **Settings → Audio transcription** and an image model in **Settings → Image generation** are optional.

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

### Ollama models (Chat, OCR, Vision, Market Analysis)

| Purpose | Recommended model | Install command |
| --- | --- | --- |
| **Chat** | `openbmb/minicpm5-2b` | `ollama pull openbmb/minicpm5-2b` |
| **OCR** (images & scanned PDFs) | `openbmb/minicpm-ocr1.0` | `ollama pull openbmb/minicpm-ocr1.0` |
| **Vision** (Vision tab) | `openbmb/minicpm-v4.6` | `ollama pull openbmb/minicpm-v4.6` |

You can also pull these from **Settings → AI engine** or pick any other installed Ollama model (if no model is configured yet, ULTRON defaults to `gemma3:1b` until you choose one in Settings). Existing conversations keep their own selected model. The configurable Vision model serves the Vision tab; Market Analysis uses its separate fixed models below.

### Market Analysis models

Market Analysis requires these two Ollama models. The dedicated OCR model is optional and is called only as a fallback when the vision pass cannot identify a symbol or timeframe:

| Role | Model | Install command |
| --- | --- | --- |
| **Reasoning (required)** | `openbmb/minicpm5-2b` | `ollama pull openbmb/minicpm5-2b` |
| **Chart vision (required)** | `openbmb/minicpm-v4.6` | `ollama pull openbmb/minicpm-v4.6` |
| **OCR fallback (optional)** | `openbmb/minicpm-ocr1.0` | `ollama pull openbmb/minicpm-ocr1.0` |

Install the reasoning and chart-vision models from **Settings → AI engine** or with the commands above. OCR is optional. A normal analysis uses one vision pass per chart and one reasoning pass. Models are not downloaded automatically.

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

Transcription runs on CPU with `INT8` by default (or on an NVIDIA GPU with `FLOAT16` if CUDA 12 cuBLAS/cuDNN libraries are already installed). The Whisper model unloads immediately after each transcription by default; set `ULTRON_AUDIO_KEEP_ALIVE` (seconds) to keep it loaded for reuse. ULTRON asks Ollama to release OCR/vision models before loading it.

### GPU acceleration

**Settings → GPU acceleration** controls GPU usage for image generation with two options:
- **Automatic** (default): Uses the available GPU backend (Vulkan, ROCm, or Metal) and shows the active device.
- **Off**: Keeps image generation on the CPU.

If GPU inference fails (missing drivers/libraries or insufficient VRAM), image generation automatically retries on CPU with the same settings. You can also enable **Low memory mode** in the **Image Gen** tab to offload weights to CPU RAM and decode images in tiles. Chat, OCR, and Vision run in Ollama, which uses your GPU automatically, and Audio transcription runs on CPU (`INT8`) by default.

---

## Using ULTRON

- **Web app:** Run `ultron` (or `./run.sh` from a clone) and open <http://localhost:5000>.
  - **Documents & OCR:** Click **IMPORT** in **Documents** (or use the paperclip button in **Chat**) to import text files, Word documents, PDFs, or PNG/JPG/WebP images. Scanned PDFs (up to 20 pages) and images are transcribed via OCR.
  - **Market Analysis:** Open **Market Analysis**, add PNG/JPG/WebP charts (up to five; 11 MB combined image payload), choose the market, and optionally enter a symbol or each chart's timeframe. Attach a per-chart OHLCV CSV (3 MB combined limit) when you have actual candle data; the engine validates it before calculating indicators. Chart screenshots alone provide visual estimates, not numerical indicator calculations. Different symbols, repeated timeframes, or uncertain timeframe matches prevent a combined multi-timeframe assessment. Analyses and original screenshots are kept in local history until deleted; analysis is informational, not a trading recommendation.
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
- **OCR failed:** Verify the OCR model (`openbmb/minicpm-ocr1.0` by default) is installed and Ollama is reachable.
- **Market Analysis unavailable:** Open **Settings → AI engine** and install the Market Analysis reasoning and Vision models. OCR is optional and only used as a fallback. Check that the selected Ollama endpoint can reach the required models.
- **Market Analysis cannot calculate indicators:** Supply an OHLCV CSV with timestamp (optional), open, high, low, close, and optional volume columns. Screenshot-only charts do not contain machine-readable candle data.
- **Audio tab says `faster-whisper` is not installed:** Restart with `./run.sh` or run `.venv/bin/pip install -r requirements.txt`.
- **Audio model download failed:** Check your connection and click **Install** again to resume.
- **Audio file could not be read:** Convert the file to MP3 or WAV and retry.
- **Image Gen tab says `stable-diffusion.cpp` is not installed:** Run `./scripts/install-engines.sh` from the ULTRON directory and restart ULTRON.
- **Out of memory during image generation:** Enable **Low memory mode**, lower the image size, use **SDXS 512**, or close memory-heavy apps.
- **`ultron-agent` stops partway through a long task:** Increase context with `/context 16k` or `/context 32k`, run `/clear` for a fresh session, or increase `ULTRON_REQUEST_TIMEOUT`.
- **Python dependencies changed:** Restart via `run.sh` or `run-agent.sh` to update `.venv`.

## License

See [LICENSE](LICENSE) for license terms.
