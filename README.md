# ultron

A local-first AI workspace built for low-end computers. ultron is a lightweight alternative to heavier AI desktops: Flask, SQLite, vanilla JavaScript, and Ollama. No Docker, Electron, React, or cloud services.

```
┌─ ULTRON ───────────────────────────────────────────────────────────────────┐
│  Home  Chat  Notes  Calendar  Memory  Evolution                          │
│                                                                            │
│  local SQLite  ──  Flask  ──  Ollama (your choice of local model) ── Search│
└────────────────────────────────────────────────────────────────────────────┘
```

## What works

- **Home dashboard** — welcome state, workspace totals, recently edited documents, today's events, upcoming events, recent conversations, and a quick prompt that starts a real chat thread.
- **Chat & Search** — persistent conversations, streaming Markdown/code responses, model switching, rename/delete, copy, regenerate, stop, and automatic titles.
  - **Document editing**: Attach `.docx`, `.txt`, `.md`, and common text/code files. Ask ultron to revise them in chat and download the result in the source file type.
  - **Web Search**: Explicit search requests run directly through the Python `ddgs` metasearch package, with clickable source links. Fetch webpage content for summaries.
- **Assistant tools** — strict application-controlled JSON tool execution loop:
  - Document read/create/edit proposals (with mandatory user approval before writing).
  - Bounded workspace file search, local file reading (`read_local_file`), and local text creation (`create_local_file`) restricted to authorized directories. Path traversal and unauthorized extensions are strictly blocked.
  - Calendar event read/create/update/delete, with direct user-requested changes.
  - Memory read/save with automatic capture of durable facts and preferences, plus bounded memory injection into every chat request.
  - Web search via `ddgs` (`web_search`) and webpage text reading (`fetch_webpage`).
- **Terminal agent** — launch `python agent.py` for an interactive Ollama coding agent with local file listing, reading, writing, search, and shell command tools. It inherits the configured model and Ollama URL; override them with `--model` and `--url`. The agent runs shell commands and writes files with your account's permissions.
- **Chat writing workspace** — document requests open a fixed chat/editor split pane. Edit directly, preview Markdown, and export `.docx` files. Existing document links open their document beside chat; the old library remains reachable from Home.
- **Email reply drafts** — paste an incoming email into chat for a locally generated, editable reply. The original stays in the conversation, and drafts can be copied or revised; ultron never sends email.
- **Documents & File Management** — create, search, rename, autosave, format as Markdown or plain text, preview, and organize into folders. Import `.docx`, `.txt`, `.md`, and common text/code files. Word import/export supports paragraphs, heading styles, lists, and basic tables; unsupported Word-specific features may not be preserved.
  - **Import**: Upload text, Markdown, JSON, CSV, or code files directly into your workspace.
  - **Export**: Export individual documents as `.md`/`.txt`, or export all documents in structured JSON.
  - **AI Writing Panel**: Streams suggestions for selected text or whole documents with one-click Accept/Reject.
- **Notes** — quickly capture and search notes, add labels and colors, pin important items, archive old notes, and recover items from trash. Chat can search, read, create, edit, pin, archive, trash, and restore notes on request.
- **Workspace Search & Context** — FTS5 indexes workspace titles and text, including Notes, when SQLite supports it, with bounded LIKE fallback. Chat retrieves a small, relevance-ranked set of local excerpts and cites the source instead of sending the full database to Ollama.
- **Calendar** — monthly, weekly, and daily views with local event creation, editing, deletion, descriptions, times, categories, upcoming/today dashboard sections, and event reminders.
- **Memory** — store facts/preferences, edit and delete them, and toggle their use. Clear durable statements from conversations are saved automatically as active notes; a bounded, importance-and-relevance-ranked profile is included in AI context for every conversation, so a preference stated earlier is available later even when the wording is different.
- **Evolution** — browse, edit, archive, and delete reusable work experiences. Confirmed calendar changes are recorded and matched with bounded keyword retrieval; failed calendar tool calls are kept as cautions and identical failed calls are not executed repeatedly in one request.
- **Memory capture** — explicit preferences, durable facts, ongoing-work statements, and reusable instructions are captured automatically from user messages; credential-like statements are rejected. Automatic memory capture can be switched off in Settings, and every saved note can be reviewed, edited, paused, or deleted.
- **Customization & Themes** — choose between Dark Onyx, OLED Black, Light Paper, and Nord Dim themes, multiple accent colors (Violet, Emerald, Cyan, Amber, Rose, Monochrome), and typography (JetBrains Mono, Modern Sans, IBM Plex Mono).
- **Settings, Backup & Restore** — customize operator name, default model, Ollama URL, temperature, system prompt, memory, web search, calendar reminder timing, and chat shortcuts. Export full workspace JSON backups or restore previous backups with atomic SQLite rollback protection.

All data lives in `instance/ultron.db` and never leaves the machine. The app binds to `127.0.0.1` by default. Workspace file operations are strictly scoped to the workspace root (`ULTRON_WORKSPACE_ROOT` or project directory by default); hidden files, dependency/build directories, symlinks, and oversized files are skipped.

## Requirements

- Python 3.10+
- [Ollama](https://ollama.com) installed, with any model you want to use pulled locally. The launch scripts start `ollama serve` when needed:

```bash
ollama pull <model-name>   # for example, any model from the Ollama library
```

Ultron discovers installed models from your configured Ollama server. Select one in **Settings → AI engine**; existing conversations keep the model they were created with.

For both the web UI and the terminal agent, we recommend trying the Ollama model `openbmb/minicpm5-2b`.

The interface runs even if Ollama is offline; chat replies show a clear connection error instead of pretending to work.

## Quick Start

### Install (Linux & macOS)

Run this command to clone ultron into `~/ultron` and add the `ultron` and `ultron-agent` commands to your Bash, Zsh, or Fish configuration:

```bash
curl -fsSL https://raw.githubusercontent.com/excellogalihs/ultron/main/install.sh | bash
```

Open a new terminal (or source the shell config shown by the installer), then run `ultron` for the web app or `ultron-agent` for the terminal agent.

### Linux & macOS

```bash
cd ultron
chmod +x run.sh
./run.sh
```

### Windows

Double-click `run.bat` or run in Command Prompt / PowerShell:

```cmd
cd ultron
run.bat
```

On first launch, the script creates `.venv` and installs dependencies. Open:

**http://localhost:5000**

### Manual setup

```bash
python3 -m venv .venv
# On Linux/macOS:
source .venv/bin/activate
# On Windows:
# .venv\Scripts\activate

pip install -r requirements.txt
python app.py
```

To work in a project, first `cd` into that project, then run Ultron's launcher by its path. The agent stays in your project directory; the launcher creates Ultron's `.venv` and installs dependencies on first use:

```bash
cd ~/Projects/my-app
~/ultron/run-agent.sh
```

Use `/model MODEL_NAME` to switch models, `/models` to list installed models, `/cwd PATH` to change directories, `/tools` to list tools, `/status` for the current configuration, `/clear` to start a fresh conversation, and `/quit` to exit. Press Ctrl+C to stop the active request. Reasoning-capable models stream their reasoning in dim text before the answer. Pass an installed model name through the launcher with `./run-agent.sh --model MODEL_NAME`.

For development with auto-reload:

```bash
ULTRON_DEBUG=1 python app.py
```

## Project Structure

```
ultron/
├── app.py                     # entry point
├── run.sh                     # Linux / macOS launcher
├── run.bat                    # Windows launcher
├── requirements.txt           # lightweight dependencies (Flask only)
├── ultron/
│   ├── __init__.py            # app factory, error handlers
│   ├── constants.py           # defaults and themes
│   ├── db.py                  # SQLite connection + schema bootstrap
│   ├── schema.sql
│   ├── helpers.py             # settings, formatting, nav context
│   ├── services/
│   │   ├── ollama.py          # stdlib Ollama client (streaming chat & tags)
│   │   ├── web_search.py      # ddgs metasearch & webpage reader
│   │   └── workspace_tools.py # bounded tool execution & security checks
│   ├── blueprints/            # home, chat, documents, calendar, memory, settings
│   ├── templates/
│   │   ├── base.html
│   │   ├── components/        # sidebar, topbar, icons, logo, empty states
│   │   └── *.html
│   └── static/
│       ├── css/               # tokens, layout, components, pages
│       ├── js/                # app + modular scripts per feature
│       ├── fonts/             # bundled JetBrains Mono (OFL)
│       └── img/               # logo, favicon
└── instance/ultron.db         # created on first run (gitignored)
```

## API Surface

| Area | Endpoints |
| --- | --- |
| Chat | `POST /chat/new`, `GET/POST /api/conversations`, `PATCH/DELETE /api/conversations/<id>`, `POST /api/conversations/<id>/stream` (SSE) |
| Documents | `GET/POST /api/documents`, `GET/PATCH/DELETE /api/documents/<id>`, `POST /api/documents/import`, `GET /api/documents/<id>/export`, `GET /api/documents/<id>/versions`, version restore, and `GET /api/documents/export-all` |
| Search | `GET /search`, `GET /api/search?q=...&type=...` |
| Notes | `GET /notes`, `GET/POST /api/notes`, `PATCH/DELETE /api/notes/<id>`, `POST /api/notes/<id>/restore` |
| Calendar | `GET/POST /api/events`, `GET/PATCH/DELETE /api/events/<id>` |
| Memory | `GET/POST /api/memories`, `PATCH/DELETE /api/memories/<id>` |
| Engine | `GET /api/ollama/status?url=...` |
| Data | `GET /settings/export`, `POST /settings/restore` |

## Testing

Run the automated test suite with:

```bash
PYTHONPATH=. .venv/bin/python -m unittest discover -s tests -v
```
