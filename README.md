# ultron

Ultron is a local AI workspace for chat, notes, documents, calendar, and personal memory. It runs on Flask, SQLite, and [Ollama](https://ollama.com); your workspace data stays on your machine.

## Install

On Linux or macOS, run:

```bash
curl -fsSL https://raw.githubusercontent.com/excellogalihs/ultron/main/install.sh | bash
```

This installs Ultron in `~/ultron` and adds two commands to your Bash, Zsh, or Fish config:

- `ultron` starts the web app.
- `ultron-agent` starts the terminal agent in the current project directory.

Open a new terminal (or source the config file named by the installer) to use the commands.

## Requirements

- Python 3.10 or newer
- Ollama installed, with a model pulled locally

For example:

```bash
ollama pull gemma3:1b
```

The launch scripts start `ollama serve` when needed. Ultron lists models installed in Ollama; choose the default in **Settings → AI engine**.

## Run from a clone

If you cloned the repo yourself, start the web app with:

```bash
./run.sh
```

On Windows, run `run.bat`. The first launch creates a virtual environment and installs Python dependencies. Then open <http://localhost:5000>.

To use the terminal agent in a project, change to that project and run:

```bash
~/ultron/run-agent.sh
```

The agent stays in the project directory. Use `/models` to list installed models, `/model NAME` to switch models, and `/help` to see the other commands.

## Data

Ultron stores its database in `instance/ultron.db` and serves the web app locally at `127.0.0.1:5000`. Workspace file tools are scoped to the active workspace.
