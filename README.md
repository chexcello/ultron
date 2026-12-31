# Ultron

Ultron is a local AI workspace for chat, research, writing, planning, and notes. It uses [Ollama](https://ollama.com) to run models on your machine and SQLite to store your workspace data locally.

## What Ultron includes

- **Chat:** Talk to a local model, search your workspace, and ask it to work with saved Ultron data. Optional web search is available for questions that need current information.
- **Deep Research:** Search the web, read sources, and save a cited Markdown report in the research library.
- **Vision:** Upload, drop, or paste an image, zoom in or view it full screen, and ask the local vision model about it. Quick actions describe the image, read its text, explain a chart or screenshot, summarize it, write alt text, or spot problems, and you can ask follow-up questions in the same conversation. Large images are resized automatically, and conversations can be saved to Documents. The vision model loads only while it answers.
- **Audio:** Play a recording with a waveform, skip and speed controls, and transcribe it on your machine with [faster-whisper](https://github.com/SYSTRAN/faster-whisper). Each transcript line has a timestamp: click it to hear that moment, and the current line is highlighted while the recording plays. Search the transcript, download it as TXT, SRT, or VTT subtitles, or save it to Documents. Speech is kept in its original language, and the Whisper model loads only while transcribing.
- **Documents:** Write and edit documents, import common text formats and Word files, and export your work. Import images and scanned PDFs to extract their text with OCR.
- **Notes, Calendar, Tasks, and Projects:** Keep everyday information together and ask chat to find or manage it when requested.
- **Skills:** Save reusable instructions, run them in Chat with slash commands such as `/eli5`, or ask Chat to manage them.
- **Memory and Evolution:** Review saved facts and preferences, and manage reusable approaches recorded from successful work.
- **ultron-agent:** Run a separate terminal coding agent in a project directory. It can inspect and edit project files, work with Git, and run commands with confirmation for actions that need it.

## Quick start

1. Install [Ollama](https://ollama.com/download) and pull a chat model: `ollama pull openbmb/minicpm5-2b`.
2. Install Ultron on Linux or macOS:

   ```bash
   curl -fsSL https://raw.githubusercontent.com/chexcello/ultron/main/install.sh | bash
   ```

3. Open a new terminal and run `ultron`, then open <http://127.0.0.1:5000>.
4. Optional: install the OCR and Vision models from **Settings → AI engine**, and a Whisper model from **Settings → Audio transcription** for the Audio tab.

The sections below cover each step in more detail.

## Requirements

- Python 3.10 or newer
- Ollama installed and running locally
- An Ollama model for chat
- Optional: a Whisper audio model for the Audio tab, installed from Settings (about 145 MB for the recommended Base model)

Ultron is designed to run locally. Model performance depends on your hardware and the model you choose.

## Install Ollama

Install Ollama for your operating system from the [official downloads page](https://ollama.com/download). Ultron’s web page can check the connection and pull models, but Ollama itself must be installed with its operating system installer.

On Linux and macOS, the launch scripts start `ollama serve` when the Ollama command is installed and a local server is not already running.

## Install Ultron

### Linux and macOS

Run the installer:

```bash
curl -fsSL https://raw.githubusercontent.com/chexcello/ultron/main/install.sh | bash
```

It clones Ultron into `~/ultron` and adds `ultron` and `ultron-agent` commands to your Bash, Zsh, or Fish shell configuration. Open a new terminal, or source the configuration file named by the installer.

To install from a clone instead, run `./run.sh` from the repository directory.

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

The model names above do not include a `:latest` suffix. You can also install them from **Settings → AI engine** after Ollama is running. Ultron lists models Ollama has installed; choose your chat model there. Existing conversations continue using their own selected model. The Vision tab uses its own vision model and does not load it for chat or other tabs.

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

Models download from Hugging Face into `instance/models/audio/`, apart from Ollama’s chat, OCR, and vision models. Ultron verifies the files before marking a model as installed. An interrupted download is never treated as installed, and the next install resumes it. After installation, transcription runs fully offline. Use **Uninstall** in the same list to free the disk space.

Transcription runs on the CPU with INT8 by default. Only one Whisper model is loaded at a time. It loads when you click **Transcribe**, stays loaded for 5 minutes so back-to-back recordings start quickly, and then unloads. Before loading, Ultron asks Ollama to release the OCR and vision models if they are still in memory.

Optional environment variables:

- `ULTRON_AUDIO_KEEP_ALIVE`: seconds to keep the Whisper model loaded after a transcription (default `300`; `0` unloads immediately).
- `ULTRON_AUDIO_MODELS_DIR`: where audio models are stored (default `instance/models/audio`).
- `ULTRON_AUDIO_DEVICE` and `ULTRON_AUDIO_COMPUTE_TYPE`: override the default `cpu` and `int8`, for example `cuda` and `float16` on a machine with an NVIDIA GPU.

## Start the web app

On Linux or macOS, run:

```bash
ultron
```

From a cloned repository, use `./run.sh`. Open [http://localhost:5000](http://localhost:5000) in your browser.

### Import documents and use OCR

Open **Documents** and click **IMPORT**. Ultron can import supported text files, Word documents, PDFs, and PNG, JPG, or WebP images. Text-based PDFs are imported directly. Images and scanned PDF pages are transcribed by the OCR model and saved as editable documents. Scanned PDF imports are limited to 20 pages.

You can also attach supported files in chat with the paperclip button. The extracted document is saved in Documents and attached to that conversation.

### Transcribe audio

Open **Audio**, choose a recording (MP3, WAV, M4A, AAC, OGG, OPUS, FLAC, WebM, MP4, and other common formats, up to 512 MB), pick an installed model, and click **Transcribe**. The transcript appears as it is recognized, with progress through the recording. Use **Copy** to copy it, **Stop** to stop early, and **Clear** to start over. Long recordings work, but take a while on older CPUs: with Base on a CPU-only machine, expect roughly real-time or slower.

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

Ultron stores its database at `instance/ultron.db` inside the Ultron repository. The web app listens on `127.0.0.1:5000`, and chat inference uses the Ollama URL configured in **Settings**. Web search is optional; when enabled, search queries are sent to DuckDuckGo. Audio transcription runs locally; the only network access is the model download from Hugging Face when you click **Install**.

The web assistant works with Ultron’s built-in workspace data. It does not browse or modify arbitrary computer files, run shell commands, or use Git. Those project tools belong to `ultron-agent`, which you launch from a terminal in the project you want to work on.

## Troubleshooting

- **Ollama connection failed:** Start Ollama and check the URL in **Settings → AI engine**. The default local URL is `http://localhost:11434`.
- **Model not found:** Install the model through Settings or run `ollama pull MODEL_NAME` in a terminal.
- **OCR failed:** Confirm `openbmb/minicpm-ocr1.0` is installed and Ollama is reachable. OCR can take longer on CPU-only machines.
- **Audio tab says faster-whisper is not installed:** Restart with `run.sh`, or run `.venv/bin/pip install -r requirements.txt`.
- **Audio model download failed:** Check your internet connection and click **Install** again; it resumes where it stopped.
- **Audio file could not be read:** The file may be damaged or in an unusual format. Convert it to MP3 or WAV and try again.
- **ultron-agent stops partway through a long task:** Raise the context with `/context 16k` or `/context 32k` if your machine has the memory, or run `/clear` and continue in a fresh session. On a slow machine, set a longer `ULTRON_REQUEST_TIMEOUT`.
- **Python dependencies changed:** Restart with `run.sh` or `run-agent.sh` so the launcher can update the virtual environment.

## License

See [LICENSE](LICENSE) for license terms.
