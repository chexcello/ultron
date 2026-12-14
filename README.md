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
curl -fsSL https://raw.githubusercontent.com/excellogalihs/ultron/main/install.sh | bash
```

It clones the repository into `~/ultron` and adds `ultron` and `ultron-agent` commands to your Bash, Zsh, or Fish configuration. Open a new terminal or source the config file named by the installer.

### Windows

Clone the repository, then run `run.bat` from Command Prompt or PowerShell. The first launch creates a virtual environment and installs Ultron’s Python dependencies.

## Requirements and model

- Python 3.10 or newer
- Ollama installed
- A local model pulled through Ollama

For the best overall experience, we recommend **`openbmb/minicpm5-2b`**:

```bash
ollama pull openbmb/minicpm5-2b
```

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

The agent starts in the current directory and can find, read, and edit files, run project commands, search the web, and inspect Git status, diffs, branches, commits, and history. It can stage or commit changes when you ask. Use `/models` to list installed models, `/model NAME` to switch models, and `/help` to see the available commands.

## Local data and privacy

Ultron stores its database in `instance/ultron.db` and serves the web app on `127.0.0.1:5000`. Chat inference runs through your configured Ollama server. Web search is optional; when enabled, search queries go to DuckDuckGo.

Both the web chat and terminal agent can explore project files, edit text, run project commands, search the web, and use Git tools. In the web chat, file paths and Git operations are scoped to `ULTRON_WORKSPACE_ROOT`, which defaults to the Ultron repository. `run_command` starts in that directory and runs with the app user's normal permissions. To use another project in the web app, set `ULTRON_WORKSPACE_ROOT` before launching Ultron:

```bash
export ULTRON_WORKSPACE_ROOT="$HOME/Projects/my-app"
ultron
```
