# ULTRON

ULTRON is a local AI workspace for chat, research, writing, planning, and notes. It uses [Ollama](https://ollama.com) to run models on your machine and SQLite to store your workspace data locally.

## What ULTRON includes

- **Chat:** Talk to a local model, search your workspace, and ask it to work with saved ULTRON data. Optional web search is available for questions that need current information.
- **Deep Research:** Search the web, read sources, and save a cited Markdown report in the research library.
- **Vision:** Upload, drop, or paste an image, zoom in or view it full screen, and ask the local vision model about it. Quick actions describe the image, read its text, explain a chart or screenshot, summarize it, write alt text, or spot problems, and you can ask follow-up questions in the same conversation. Large images are resized automatically, and conversations can be saved to Documents. The vision model loads only while it answers.
- **Audio:** Play a recording with a waveform, skip and speed controls, and transcribe it on your machine with [whisper.cpp](https://github.com/ggml-org/whisper.cpp). Each transcript line has a timestamp: click it to hear that moment, and the current line is highlighted while the recording plays. Search the transcript, download it as TXT, SRT, or VTT subtitles, or save it to Documents. Speech is kept in its original language, and the Whisper model is in memory only while it transcribes.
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
- Optional, for the Audio and Image tabs: `git`, `cmake`, and a C++ compiler to build the local engines (see [Local audio and image engines](#local-audio-and-image-engines)), and optionally FFmpeg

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

It clones ULTRON into `~/ultron`, installs the local audio and image engines (skip them with `ULTRON_SKIP_ENGINES=1`), and adds `ultron` and `ultron-agent` commands to your Bash, Zsh, or Fish shell configuration. Open a new terminal, or source the configuration file named by the installer.

To install from a clone instead, run `./run.sh` from the repository directory, and `./scripts/install-engines.sh` for the Audio and Image tabs.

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

### Local audio and image engines

The Audio and Image tabs do not use Ollama. They run two local programs as needed:

- **[whisper.cpp](https://github.com/ggml-org/whisper.cpp)** (`whisper-cli`) for speech-to-text.
- **[stable-diffusion.cpp](https://github.com/leejet/stable-diffusion.cpp)** (`sd-cli`) for text-to-image.

The Linux and macOS installer sets them up. To install them yourself, or again later, run this from the ULTRON folder:

```bash
./scripts/install-engines.sh          # both
./scripts/install-engines.sh whisper  # Audio tab only
./scripts/install-engines.sh sd       # Image tab only
```

whisper.cpp is built from source, which takes a few minutes and needs `git`, `cmake`, and a C++ compiler (on Debian/Ubuntu, `sudo apt install build-essential cmake`; on macOS, `xcode-select --install`). It is built CPU-only and tuned for your processor. On Linux x86_64 and Apple Silicon Macs, stable-diffusion.cpp uses the project's official prebuilt CPU release. The script checks the release's SHA-256, and the program picks the best code path for your CPU when it runs, from SSE4.2 processors up. On other systems, or where the prebuilt program does not run (for example an older Linux), it is built from source. That build is large and can take 20 minutes or more on older machines.

Each program goes in its own folder under `instance/engines/`. ULTRON also finds `whisper-cli` and `sd-cli` on your `PATH`, or at the paths given in `ULTRON_WHISPER_CLI` and `ULTRON_SD_CLI`. The tabs show a clear message when an engine is missing, and the rest of ULTRON works without them. FFmpeg is optional. With FFmpeg installed, the Audio tab reads almost any audio or video format. Without it, the Audio tab reads only WAV, MP3, FLAC, and OGG Vorbis files.

### Audio transcription models

Whisper models are whisper.cpp GGML files. They are downloaded only when you ask for one:

1. Open **Settings → Audio transcription**.
2. Click **Install** next to a model. The row shows the real download progress, and you can cancel it.
3. Choose the **Default audio model** and click **Save settings**.

| Model | Download | Notes |
| --- | --- | --- |
| Tiny (Q5_1) | ~31 MB | Smallest and fastest. For very old or 4 GB RAM PCs. |
| Tiny | ~74 MB | Fast, least accurate. |
| Base (Q5_1) | ~57 MB | Default. Recommended for low-end PCs and 8 GB RAM, CPU only. |
| Base | ~141 MB | Unquantized Base. |
| Small (Q5_1) | ~181 MB | More accurate, noticeably slower on older CPUs. |
| Small | ~465 MB | Unquantized Small. Needs about 1 GB of free RAM. |
| Medium (Q5_0) | ~514 MB | Slow on CPU; needs about 2 GB of free RAM. |
| Large v3 Turbo (Q5_0) | ~547 MB | Most accurate here. Slow on CPU; best on strong hardware. |

All of these are multilingual models, so speech stays in the language it was spoken in. Q5 models are quantized: they are smaller and use less RAM, with little loss in accuracy. Models download from the official `ggerganov/whisper.cpp` Hugging Face repository into `instance/models/audio/`, separate from Ollama's chat, OCR, and vision models. ULTRON checks each file's size and SHA-256 before it counts as installed. An interrupted download never counts as installed, and the next **Install** (shown as **Resume**) continues where it stopped. Once installed, transcription runs fully offline. Use **Uninstall** in the same list to free the disk space.

Transcription runs on the CPU. whisper-cli loads the model when you click **Transcribe** and frees all its memory when the transcription finishes, so no audio model stays in RAM. Before it starts, ULTRON asks Ollama to release the OCR and vision models if they are still loaded. Models from the earlier faster-whisper version of ULTRON are not used and can be deleted from `instance/models/audio/`.

### Image generation models

Image models are stable-diffusion.cpp GGUF files, installed the same way from **Settings → Image generation**:

| Model | Download | Notes |
| --- | --- | --- |
| SDXS 512 (Q8_0) | ~651 MB | Default. One step at 512×512; the fastest choice for low-end PCs. |
| SD-Turbo (Q8_0) | ~1.9 GB | Better detail in about 4 steps. Needs about 3 GB of free RAM. |
| Stable Diffusion 1.5 (Q4_0) | ~1.5 GB | Classic SD 1.5 with negative prompts. Slow on CPU (20 steps). |

Models download into `instance/models/image/` and are checked against their SHA-256 before use. Each model starts with the settings it was made for. SDXS and SD-Turbo are distilled to run with guidance 1, so they ignore negative prompts. sd-cli loads the model only while it generates an image and frees the memory when the image is done.

Optional environment variables:

- `ULTRON_AUDIO_MODELS_DIR` and `ULTRON_IMAGE_MODELS_DIR`: where models are stored (default `instance/models/audio` and `instance/models/image`).
- `ULTRON_IMAGES_DIR`: where generated images are saved (default `instance/images`).
- `ULTRON_ENGINES_DIR`: where the engines are installed (default `instance/engines`).
- `ULTRON_WHISPER_CLI`, `ULTRON_SD_CLI`, and `ULTRON_FFMPEG`: full paths to the programs, to use builds you made yourself.
- `ULTRON_ENGINE_THREADS`: CPU threads for both engines (default: up to 4).
- `ULTRON_AUDIO_GPU=1`: let a GPU-enabled whisper.cpp build use the GPU. ULTRON runs it on the CPU by default.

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

Open **Audio**, choose a recording (MP3, WAV, M4A, AAC, OGG, OPUS, FLAC, WebM, MP4, and other common formats, up to 512 MB), pick an installed model, and click **Transcribe**. The transcript appears as it is recognized, with progress through the recording. Use **Copy** to copy it, **Stop** to stop early, and **Clear** to start over. Without FFmpeg, only WAV, MP3, FLAC, and OGG Vorbis files can be read. Long recordings work, but take longer on older CPUs; Tiny (Q5_1) and Base (Q5_1) are the quickest.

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

ULTRON stores its database at `instance/ultron.db` inside the ULTRON repository. The web app listens on `127.0.0.1:5000`, and chat inference uses the Ollama URL configured in **Settings**. Web search is optional; when enabled, search queries are sent to DuckDuckGo. Audio transcription and image generation run locally. Their only network access is the model download from Hugging Face when you click **Install**, and fetching the engines when you run the engine installer. Prompts, recordings, transcripts, and images stay on your computer.

The web assistant works with ULTRON’s built-in workspace data. It does not browse or modify arbitrary computer files, run shell commands, or use Git. Those project tools belong to `ultron-agent`, which you launch from a terminal in the project you want to work on.

## Troubleshooting

- **Ollama connection failed:** Start Ollama and check the URL in **Settings → AI engine**. The default local URL is `http://localhost:11434`.
- **Model not found:** Install the model through Settings or run `ollama pull MODEL_NAME` in a terminal.
- **OCR failed:** Confirm the OCR model chosen in Settings (default `openbmb/minicpm-ocr1.0`) is installed and Ollama is reachable. OCR can take longer on CPU-only machines.
- **Audio or Image tab says whisper.cpp or stable-diffusion.cpp is not installed:** Run `./scripts/install-engines.sh` from the ULTRON folder, then restart ULTRON. If the build fails, install `git`, `cmake`, and a C++ compiler first; the error names the build log.
- **Model download failed:** Check your internet connection and click **Resume**; it continues where it stopped. A file that fails its SHA-256 check is deleted, and the next install starts again.
- **Audio file could not be read:** The file may be damaged or in an unusual format. Install FFmpeg, or convert it to WAV or MP3 and try again.
- **Not enough memory for an image:** Turn on **Low memory mode**, pick a smaller size, or use SDXS 512. Close other apps that use a lot of RAM.
- **ultron-agent stops partway through a long task:** Raise the context with `/context 16k` or `/context 32k` if your machine has the memory, or run `/clear` and continue in a fresh session. On a slow machine, set a longer `ULTRON_REQUEST_TIMEOUT`.
- **Python dependencies changed:** Restart with `run.sh` or `run-agent.sh` so the launcher can update the virtual environment.

## License

See [LICENSE](LICENSE) for license terms.
