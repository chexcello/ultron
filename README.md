# ULTRON

ULTRON is a local AI workspace for chat, research, writing, planning, and notes. It uses [Ollama](https://ollama.com) to run models on your machine and SQLite to store your workspace data locally.

## What ULTRON includes

- **Chat:** Talk to a local model, search your workspace, and ask it to work with saved ULTRON data. Optional web search is available for questions that need current information.
- **Deep Research:** Search the web, read sources, and save a cited Markdown report in the research library.
- **Vision:** Upload, drop, or paste an image, zoom in or view it full screen, and ask the local vision model about it. Quick actions describe the image, read its text, explain a chart or screenshot, summarize it, write alt text, or spot problems, and you can ask follow-up questions in the same conversation. Large images are resized automatically, and conversations can be saved to Documents. The vision model loads only while it answers.
- **Audio:** Play a recording with a waveform, skip and speed controls, and transcribe it on your machine with [faster-whisper](https://github.com/SYSTRAN/faster-whisper). Each transcript line has a timestamp: click it to hear that moment, and the current line is highlighted while the recording plays. Search the transcript, download it as TXT, SRT, or VTT subtitles, or save it to Documents. Speech is kept in its original language, and the Whisper model loads only while transcribing.
- **Image:** Describe a picture and generate it on your machine with [stable-diffusion.cpp](https://github.com/leejet/stable-diffusion.cpp). The tab shows real step-by-step progress, and you can stop a generation, reuse an image's prompt and seed, and download or delete images from the local gallery. Image models download only when you install them.
- **Documents:** Write and edit documents, import common text formats and Word files, and export your work. Import images and scanned PDFs to extract their text with OCR.
- **Notes, Calendar, Tasks, and Projects:** Keep everyday information together and ask chat to find or manage it when requested.
- **Memory and Evolution:** Review saved facts and preferences, and manage reusable approaches recorded from successful work.
- **ultron-agent:** Run a separate terminal coding agent in a project directory. It can inspect and edit project files, work with Git, and run commands with confirmation for actions that need it.

## Quick start

1. Install [Ollama](https://ollama.com/download) and pull a chat model: `ollama pull openbmb/minicpm5-2b`.
2. Install ULTRON on Linux or macOS:

   ```bash
   curl -fsSL https://raw.githubusercontent.com/chexcello/ultron/main/install.sh | bash
   ```

3. Open a new terminal and run `ultron`, then open <http://127.0.0.1:5000>.
4. Optional: install the OCR and Vision models from **Settings → AI engine**, a Whisper model from **Settings → Audio transcription** for the Audio tab, and an image model from **Settings → Image generation** for the Image tab.

The sections below cover each step in more detail.

## Requirements

- Python 3.10 or newer
- Ollama installed and running locally
- An Ollama model for chat
- Optional, for the Image tab: the local image engine (see [Local image engine](#local-image-engine)); building it from source needs `git`, `cmake`, and a C++ compiler

ULTRON is designed to run locally. Model performance depends on your hardware and the model you choose.

## Install Ollama

Install Ollama for your operating system from the [official downloads page](https://ollama.com/download). ULTRON’s web page can check the connection and pull models, but Ollama itself must be installed with its operating system installer.

On Linux and macOS, the launch scripts start `ollama serve` when the Ollama command is installed and a local server is not already running.

## Install ULTRON

### Linux and macOS

Run the installer:

```bash
curl -fsSL https://raw.githubusercontent.com/chexcello/ultron/main/install.sh | bash
```

It clones ULTRON into `~/ultron`, installs the local image engine (skip it with `ULTRON_SKIP_ENGINES=1`), and adds `ultron` and `ultron-agent` commands to your Bash, Zsh, or Fish shell configuration. Open a new terminal, or source the configuration file named by the installer.

To install from a clone instead, run `./run.sh` from the repository directory, and `./scripts/install-engines.sh` for the Image tab.

## Install models

The recommended chat model is **`openbmb/minicpm5-2b`**:

```bash
ollama pull openbmb/minicpm5-2b
```

For image OCR and scanned PDF pages, install **`openbmb/minicpm-ocr1.0`**:

```bash
ollama pull openbmb/minicpm-ocr1.0
```

For the Vision tab (image questions and descriptions), install **`openbmb/minicpm-v4.6`**:

```bash
ollama pull openbmb/minicpm-v4.6
```

You can also install them from **Settings → AI engine** after Ollama is running. To use a different OCR or vision model, install it in Ollama and pick it under **OCR model** or **Vision model** in **Settings → AI engine**. ULTRON lists models Ollama has installed; choose your chat model there. Existing conversations continue using their own selected model. The Vision tab uses its own vision model and does not load it for chat or other tabs.

### Local image engine

The Image tab does not use Ollama. It runs [stable-diffusion.cpp](https://github.com/leejet/stable-diffusion.cpp) (`sd-cli`). The Linux and macOS installer sets it up. To install it yourself, or again later, run this from the ULTRON folder:

```bash
./scripts/install-engines.sh
```

On Linux x86_64 and Apple Silicon Macs, stable-diffusion.cpp uses one of the project's official prebuilt releases, checked against its SHA-256. The script picks the one for your graphics card, so images are made on the GPU:

| This computer has | Build installed |
| --- | --- |
| An NVIDIA GPU (`nvidia-smi` works) | CUDA 12 (about a 1.1 GB download) |
| An AMD GPU with ROCm installed | ROCm |
| Any GPU with a Vulkan driver (NVIDIA, AMD, Intel) | Vulkan (about 40 MB) |
| An Apple Silicon Mac | Metal (the macOS build) |
| No usable GPU | CPU |

Each GPU build is kept only if it runs and sees a GPU; otherwise the script tries the next one and ends with the CPU build, which picks the best code path for your processor, from SSE4.2 up. Set `ULTRON_SD_BACKEND=cpu`, `cuda`, `vulkan` or `rocm` to choose one yourself. On other systems, or where no prebuilt program runs (for example an older Linux), it is built from source, with CUDA or Vulkan when their SDKs are installed. That build is large and can take 20 minutes or more on older machines. If you add a GPU or install its drivers later, run the script again to switch to a GPU build.

It goes in `instance/engines/stable-diffusion.cpp/`, with a `build-info.json` that tells ULTRON which backend it uses. ULTRON also finds `sd-cli` on your `PATH`, or at the path given in `ULTRON_SD_CLI`. The Image tab shows a clear message when the engine is missing, and the rest of ULTRON works without it.

### Audio transcription models

The Audio tab uses **faster-whisper**, not Ollama. Its Python package is listed in `requirements.txt`, and `run.sh` installs it automatically. Whisper models are downloaded separately and only when you ask for them:

1. Open **Settings → Audio transcription**.
2. Click **Install** next to a model. The row shows real download progress, and you can cancel it.
3. Choose the **Default audio model** and click **Save settings**.

| Model | Download | Notes |
| --- | --- | --- |
| Tiny | ~75 MB | Fastest, least accurate. |
| Base | ~145 MB | Default. Recommended for 8 GB RAM and CPU-only machines. |
| Small | ~485 MB | More accurate, noticeably slower on older CPUs. |
| Medium | ~1.5 GB | Slow on CPU; needs several GB of free RAM. |
| Large (v3) | ~3.1 GB | Very slow on CPU; best on strong hardware. |

Models download from Hugging Face into `instance/models/audio/`, apart from Ollama’s chat, OCR, and vision models. ULTRON verifies the files before marking a model as installed. An interrupted download is never treated as installed, and the next install resumes it. After installation, transcription runs fully offline. Use **Uninstall** in the same list to free the disk space.

On a computer with an NVIDIA GPU, transcription runs on the GPU with FLOAT16, which is much faster. `run.sh` installs the CUDA libraries faster-whisper needs (cuBLAS and cuDNN, about 1.5 GB, once) when it finds an NVIDIA GPU; set `ULTRON_SKIP_CUDA=1` to skip them. Without an NVIDIA GPU, or if the GPU can't be used, it runs on the CPU with INT8. Only one Whisper model is loaded at a time. It loads when you click **Transcribe**, stays loaded for 5 minutes so back-to-back recordings start quickly, and then unloads. Before loading, ULTRON asks Ollama to release the OCR and vision models if they are still in memory.

### Image generation models

Image models are stable-diffusion.cpp GGUF files, installed the same way from **Settings → Image generation**:

| Model | Download | Notes |
| --- | --- | --- |
| SDXS 512 (Q8_0) | ~651 MB | Default. One step at 512×512; the fastest choice for low-end PCs. |
| SD-Turbo (Q8_0) | ~1.9 GB | Better detail in about 4 steps. Needs about 3 GB of free RAM. |
| Stable Diffusion 1.5 (Q4_0) | ~1.5 GB | Classic SD 1.5 with negative prompts. Slow on CPU (20 steps). |

Models download into `instance/models/image/` and are checked against their SHA-256 before use. Each model starts with the settings it was made for. SDXS and SD-Turbo are distilled to run with guidance 1, so they ignore negative prompts. sd-cli loads the model only while it generates an image and frees the memory when the image is done.

Optional environment variables:

- `ULTRON_AUDIO_KEEP_ALIVE`: seconds to keep the Whisper model loaded after a transcription (default `300`; `0` unloads immediately).
- `ULTRON_AUDIO_MODELS_DIR`: where audio models are stored (default `instance/models/audio`).
- `ULTRON_AUDIO_DEVICE` and `ULTRON_AUDIO_COMPUTE_TYPE`: force a device and compute type for transcription (for example `cpu` and `int8`), overriding the automatic choice.
- `ULTRON_SKIP_CUDA`: set to `1` so `run.sh` does not install the CUDA libraries for GPU transcription.
- `ULTRON_SD_BACKEND`: which stable-diffusion.cpp build `install-engines.sh` installs (`auto`, `cpu`, `cuda`, `vulkan` or `rocm`; default `auto`).
- `ULTRON_IMAGE_MODELS_DIR`: where image models are stored (default `instance/models/image`).
- `ULTRON_IMAGES_DIR`: where generated images are saved (default `instance/images`).
- `ULTRON_ENGINES_DIR`: where the image engine is installed (default `instance/engines`).
- `ULTRON_SD_CLI`: full path to `sd-cli`, to use a build you made yourself.
- `ULTRON_ENGINE_THREADS`: CPU threads for image generation (default: up to 4).

### GPU acceleration

**Settings → GPU acceleration** controls whether the Audio and Image tabs use the GPU. **Automatic** (the default) uses it when one is available, and the section shows where each one runs. **Off** keeps both on the CPU. If the GPU fails (drivers, missing libraries, or not enough video memory), ULTRON falls back to the CPU on its own: transcription reloads on the CPU, and an image that fails before sampling starts is made again on the CPU with the same settings. Chat, OCR and vision run in Ollama, which uses your GPU automatically. On a GPU, **Low memory mode** in the Image tab also keeps the model weights in RAM and moves them to video memory only while they're needed.

## Start the web app

On Linux or macOS, run:

```bash
ultron
```

From a cloned repository, use `./run.sh`. Open [http://localhost:5000](http://localhost:5000) in your browser.

### Import documents and use OCR

Open **Documents** and click **IMPORT**. ULTRON can import supported text files, Word documents, PDFs, and PNG, JPG, or WebP images. Text-based PDFs are imported directly. Images and scanned PDF pages are transcribed by the OCR model and saved as editable documents. Scanned PDF imports are limited to 20 pages.

You can also attach supported files in chat with the paperclip button. The extracted document is saved in Documents and attached to that conversation.

### Transcribe audio

Open **Audio**, choose a recording (MP3, WAV, M4A, AAC, OGG, OPUS, FLAC, WebM, MP4, and other common formats, up to 512 MB), pick an installed model, and click **Transcribe**. The transcript appears as it is recognized, with progress through the recording. Use **Copy** to copy it, **Stop** to stop early, and **Clear** to start over. Long recordings work, but take a while on older CPUs: with Base on a CPU-only machine, expect roughly real-time or slower.

### Generate images

Open **Image**, describe the picture, and click **Generate** (or press Ctrl+Enter). Progress shows the model loading, each sampling step, and the decoding. **Stop** cancels at once. Under **Advanced settings** you can change the size (256 to 768 pixels), steps, guidance, sampler, and seed (−1 picks a random one), and turn on **Low memory mode**, which decodes the image in tiles to use less RAM. Every image is saved with its prompt and settings in the gallery below the result. Click a thumbnail to view it, use **Reuse settings** to make variations, and **Download** to save the PNG. SDXS 512 is by far the quickest model; SD 1.5 runs 20 steps and can take several minutes per image on an older CPU.

## Use ultron-agent

On Linux or macOS, change into the project directory you want to work in, then start the agent:

```bash
cd path/to/your/project
ultron-agent
```

The agent starts in the current directory. It can read and edit project files, search code, inspect Git state, and run project commands. It asks before actions such as running shell commands, deleting files, starting background processes, or changing Git state.

In the agent, use `/help` to see available commands. Handy commands include `/tools` to list tools, `/models` to see installed models, `/model NAME` to switch models, `/cwd PATH` to change directories, `/undo` to revert its last file change, and `/status` to inspect the current session.

Long tasks need room in the model's context window. If the agent warns that older tool output was left out, raise the context with `/context 16k` or `/context 32k` (larger values use more memory and can slow a local model), or start fresh with `/clear`. Use `/think on` or `/think off` to toggle reasoning on models that support it.

Optional environment variables for the agent:

- `ULTRON_MODEL`: the model to start with, instead of the default chosen in Settings.
- `ULTRON_OLLAMA_URL`: the Ollama URL (default `http://localhost:11434`).
- `ULTRON_REQUEST_TIMEOUT`: seconds to wait for one model reply before giving up (default `600`). Press Ctrl+C to stop a reply at any time.
- `ULTRON_KEEP_ALIVE`: how long Ollama keeps the agent's model loaded between requests (default `30m`).

## Local data and privacy

ULTRON stores its database at `instance/ultron.db` inside the ULTRON repository. The web app listens on `127.0.0.1:5000`, and chat inference uses the Ollama URL configured in **Settings**. Web search is optional; when enabled, search queries are sent to DuckDuckGo. Audio transcription runs locally; the only network access is the model download from Hugging Face when you click **Install**. Image generation also runs locally; it uses the network only to download a model when you click **Install**, and to fetch the engine when you run the engine installer.

The web assistant works with ULTRON’s built-in workspace data. It does not browse or modify arbitrary computer files, run shell commands, or use Git. Those project tools belong to `ultron-agent`, which you launch from a terminal in the project you want to work on.

## Troubleshooting

- **Ollama connection failed:** Start Ollama and check the URL in **Settings → AI engine**. The default local URL is `http://localhost:11434`.
- **Model not found:** Install the model through Settings or run `ollama pull MODEL_NAME` in a terminal.
- **OCR failed:** Confirm the OCR model chosen in Settings (default `openbmb/minicpm-ocr1.0`) is installed and Ollama is reachable. OCR can take longer on CPU-only machines.
- **Audio tab says faster-whisper is not installed:** Restart with `run.sh`, or run `.venv/bin/pip install -r requirements.txt`.
- **Audio model download failed:** Check your internet connection and click **Install** again; it resumes where it stopped.
- **Audio file could not be read:** The file may be damaged or in an unusual format. Convert it to MP3 or WAV and try again.
- **Image tab says stable-diffusion.cpp is not installed:** Run `./scripts/install-engines.sh` from the ULTRON folder, then restart ULTRON.
- **Not enough memory for an image:** Turn on **Low memory mode**, pick a smaller size, or use SDXS 512. Close other apps that use a lot of RAM.
- **ultron-agent stops partway through a long task:** Raise the context with `/context 16k` or `/context 32k` if your machine has the memory, or run `/clear` and continue in a fresh session. On a slow machine, set a longer `ULTRON_REQUEST_TIMEOUT`.
- **Python dependencies changed:** Restart with `run.sh` or `run-agent.sh` so the launcher can update the virtual environment.

## License

See [LICENSE](LICENSE) for license terms.
