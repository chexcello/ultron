# Ultron

Ultron is a local AI workspace for chat, research, writing, planning, and notes. It uses [Ollama](https://ollama.com) to run models on your machine and SQLite to store your workspace data locally.

## What Ultron includes

- **Chat:** Talk to a local model, search your workspace, and ask it to work with saved Ultron data. Optional web search is available for questions that need current information.
- **Deep Research:** Search the web, read sources, and save a cited Markdown report in the research library.
- **Vision:** Upload an image and ask the local vision model to describe it, explain it, or read visible text. The vision model loads only when you use the Vision tab.
- **Documents:** Write and edit documents, import common text formats and Word files, and export your work. Import images and scanned PDFs to extract their text with OCR.
- **Notes, Calendar, Tasks, and Projects:** Keep everyday information together and ask chat to find or manage it when requested.
- **Skills:** Save reusable instructions, run them in Chat with slash commands such as `/eli5`, or ask Chat to manage them.
- **Memory and Evolution:** Review saved facts and preferences, and manage reusable approaches recorded from successful work.
- **ultron-agent:** Run a separate terminal coding agent in a project directory. It can inspect and edit project files, work with Git, and run commands with confirmation for actions that need it.

## Requirements

- Python 3.10 or newer
- Ollama installed and running locally
- An Ollama model for chat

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

## Start the web app

On Linux or macOS, run:

```bash
ultron
```

From a cloned repository, use `./run.sh`. Open [http://localhost:5000](http://localhost:5000) in your browser.

### Import documents and use OCR

Open **Documents** and click **IMPORT**. Ultron can import supported text files, Word documents, PDFs, and PNG, JPG, or WebP images. Text-based PDFs are imported directly. Images and scanned PDF pages are transcribed by the OCR model and saved as editable documents. Scanned PDF imports are limited to 20 pages.

You can also attach supported files in chat with the paperclip button. The extracted document is saved in Documents and attached to that conversation.

## Use ultron-agent

On Linux or macOS, change into the project directory you want to work in, then start the agent:

```bash
cd path/to/your/project
ultron-agent
```

The agent starts in the current directory. It can read and edit project files, search code, inspect Git state, and run project commands. It asks before actions such as running shell commands, deleting files, starting background processes, or changing Git state.

In the agent, use `/help` to see available commands. Handy commands include `/tools` to list tools, `/models` to see installed models, `/model NAME` to switch models, `/cwd PATH` to change directories, `/undo` to revert its last file change, and `/status` to inspect the current session.

## Local data and privacy

Ultron stores its database at `instance/ultron.db` inside the Ultron repository. The web app listens on `127.0.0.1:5000`, and chat inference uses the Ollama URL configured in **Settings**. Web search is optional; when enabled, search queries are sent to DuckDuckGo.

The web assistant works with Ultron’s built-in workspace data. It does not browse or modify arbitrary computer files, run shell commands, or use Git. Those project tools belong to `ultron-agent`, which you launch from a terminal in the project you want to work on.

## Troubleshooting

- **Ollama connection failed:** Start Ollama and check the URL in **Settings → AI engine**. The default local URL is `http://localhost:11434`.
- **Model not found:** Install the model through Settings or run `ollama pull MODEL_NAME` in a terminal.
- **OCR failed:** Confirm `openbmb/minicpm-ocr1.0` is installed and Ollama is reachable. OCR can take longer on CPU-only machines.
- **Python dependencies changed:** Restart with `run.sh` or `run-agent.sh` so the launcher can update the virtual environment.

## License

See [LICENSE](LICENSE) for license terms.
