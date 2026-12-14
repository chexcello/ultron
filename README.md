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

The agent starts in the current directory and can find, read, and edit files, run project commands, search the web, and inspect Git status, diffs, branches, commits, and history. It asks before running shell commands or changing Git state. Use `/models` to list installed models, `/model NAME` to switch models, and `/help` to see the available commands.

## Local data and privacy

Ultron stores its database in the installed Ultron copy's `instance/ultron.db` and serves the web app on `127.0.0.1:5000`. The selected project workspace is separate from this app data directory. Chat inference runs through your configured Ollama server. Web search is optional; when enabled, search queries go to DuckDuckGo.

The web app is the focused workspace assistant. Its file and Git tools are limited to one workspace directory on the machine running the web server. When you start it with `ultron`, `./run.sh`, or `run.bat`, that directory defaults to the directory you were in when you launched it. For example, to work in a project:

```bash
cd "$HOME/Projects/my-app"
ultron
```

Set `ULTRON_WORKSPACE_ROOT` before launch to choose a different workspace directory; this overrides the launch directory. If you start Flask directly instead of using a launcher, the default workspace is the Ultron repository. The web app cannot run shell commands or browse outside its selected workspace.

`ultron-agent` is the local terminal agent. It starts in the directory from which you run `ultron-agent`, can work with other local paths when asked, and runs shell commands on the computer. It asks before running shell commands or changing Git state. Both programs run as your normal user account; the web app's file and Git tools are workspace-scoped, while the terminal agent has broader local access.
