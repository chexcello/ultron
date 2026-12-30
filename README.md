# ultron

Ultron is a local AI workspace for chat, notes, documents, calendar, and personal memory. It runs with Flask, SQLite, and [Ollama](https://ollama.com), keeping workspace data on your machine.

## What you can do

- Chat with a local Ollama model, search the web when you ask, and use tools to work with your workspace.
- Use the dedicated Deep Research tab to gather web sources, generate a cited report, and keep it in the research library.
- Create and edit notes and documents, including importing and exporting common text formats and Word files.
- Keep events, preferences, and useful memories in one local workspace.
- Run the terminal agent in a project directory to inspect and edit files or run commands.

## Install

### Linux and macOS

Run this one-line installer:

```bash
curl -fsSL https://raw.githubusercontent.com/chexcello/ultron/main/install.sh | bash
```

It clones the repository into `~/ultron` and adds `ultron` and `ultron-agent` commands to your Bash, Zsh, or Fish configuration. Open a new terminal or source the config file named by the installer.

### Windows

Clone the repository, then run `run.bat` from Command Prompt or PowerShell. The first launch creates a virtual environment and installs Ultron’s Python dependencies.

## Requirements and model

- Python 3.10 or newer
- Ollama installed
- A local model pulled through Ollama

For the best overall experience, we recommend **`openbmb/minicpm5-2b`** (no `:latest` suffix):

```bash
ollama pull openbmb/minicpm5-2b
```

For OCR of images and scanned PDF pages, install **`openbmb/minicpm-ocr1.0`**:

```bash
ollama pull openbmb/minicpm-ocr1.0
```

You can also install either model in **Settings → AI engine**. In Documents, choose **IMPORT** to add text files, PDFs, or images. Text PDFs are extracted directly; scanned PDFs and PNG, JPG, or WebP images use the OCR model. Scanned PDF imports are limited to 20 pages.

The launch scripts start `ollama serve` automatically on Linux and macOS when it isn’t already running. Ultron discovers models installed in Ollama; choose the default in **Settings → AI engine**. You can use any model available in your local Ollama installation.

## Start Ultron

After installing on Linux or macOS, start the web app with:

```bash
ultron
```

Or, from a cloned repository, run `./run.sh`. On Windows, run `run.bat`. Open <http://localhost:5000> in your browser.

To launch the terminal agent for a project, first change into that project directory, then run:

```bash
ultron-agent
```

The agent starts in the current directory. It can explore a project, read and edit files, search with ripgrep, compare files, move or copy files, and undo its own last file change. It can inspect Git status, diffs, logs, branches, stashes, tags, remotes, and blame, and create commits, merges, fetches, pulls, and pushes. It can run project commands, start and monitor background processes, inspect system, disk, PATH, and environment details, make HTTP requests, download files, search the web, and check Python syntax or run a test suite.

It asks before running shell commands, deleting files or directories, overwriting a destination, starting a background process, or changing Git state. Use `/models` to list installed models, `/model NAME` to switch models, `/cwd PATH` to change projects, `/tools` to list every tool, `/undo` to revert the last file change, `/status` to inspect the session, `/save` to export the transcript, `/compact` to shorten the conversation, and `/help` to see every command.

## Local data and privacy

Ultron stores its app data in the installed Ultron copy's `instance/ultron.db` and serves the web app on `127.0.0.1:5000`. Chat inference runs through your configured Ollama server. Web search is optional; when enabled, search queries go to DuckDuckGo.

The web app works with Ultron's built-in data, such as its Notes, Documents, Calendar, Memory, and Evolution records. It has no tools for browsing or changing other files on your computer, running shell commands, or accessing Git repositories.

`ultron-agent` is the local terminal agent and the only Ultron version with tools for your computer's project files, shell commands, and Git repositories. It starts in the directory from which you run `ultron-agent` and can work with other local paths when you ask. It asks before running shell commands, deleting files, starting background processes, or changing Git state.
