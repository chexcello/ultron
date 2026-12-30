"""Tools used by the Ultron terminal agent.

Every tool returns a plain string that is sent back to the model as the tool
result.  Paths are resolved from the agent's current working directory unless a
tool explicitly accepts another root.  Tools never import the interactive UI so
they can be exercised directly from tests.
"""

import ast
import difflib
import fnmatch
import hashlib
import itertools
import json
import os
import platform
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib import parse as urlparse
from urllib import request as urlrequest
from urllib.error import HTTPError, URLError

from .services import web_search


MAX_FILE_BYTES = 5_000_000
MAX_OUTPUT_CHARS = 60_000
DEFAULT_COMMAND_TIMEOUT = 600
MAX_COMMAND_TIMEOUT = 3600
MAX_TOOL_ROUNDS = 50
BACKUP_LIMIT = 50
BACKUP_BYTES = 5_000_000

SKIP_DIRS = {
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "env",
    "node_modules",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
    ".idea",
    ".next",
    "dist",
    "build",
    "target",
}

TEXT_EXTENSIONS = {
    ".c", ".cc", ".cpp", ".css", ".go", ".h", ".hpp", ".html", ".ini", ".java",
    ".js", ".json", ".jsx", ".kt", ".lua", ".md", ".php", ".pl", ".py", ".rb",
    ".rs", ".scss", ".sh", ".sql", ".svelte", ".swift", ".toml", ".ts", ".tsx",
    ".txt", ".vue", ".xml", ".yaml", ".yml", ".zsh",
}

MANIFEST_FILES = (
    "package.json", "pyproject.toml", "requirements.txt", "setup.py", "setup.cfg",
    "Pipfile", "poetry.lock", "Cargo.toml", "go.mod", "go.sum", "Gemfile",
    "composer.json", "pom.xml", "build.gradle", "Makefile", "Dockerfile",
    "docker-compose.yml", "compose.yml", "CMakeLists.txt", "tsconfig.json",
    "vite.config.ts", "next.config.js", "next.config.mjs", "ruff.toml",
    "tox.ini", "pytest.ini",
)

EXCLUDE_GLOBS = (
    "!**/.git/**",
    "!**/.hg/**",
    "!**/.svn/**",
    "!**/.venv/**",
    "!**/venv/**",
    "!**/node_modules/**",
    "!**/__pycache__/**",
    "!**/dist/**",
    "!**/build/**",
    "!**/target/**",
    "!**/.mypy_cache/**",
    "!**/.pytest_cache/**",
    "!**/.ruff_cache/**",
)


class AgentCancelled(Exception):
    """The user stopped the active model or command request."""


class _ToolContext:
    """Small container for the cancellation and approval hooks."""

    __slots__ = ("cancel_event", "confirm_command")

    def __init__(self, cancel_event=None, confirm_command=None):
        self.cancel_event = cancel_event
        self.confirm_command = confirm_command


def _clean_path_text(raw):
    value = str(raw or ".").strip()
    if len(value) >= 2 and value[-1] in ".,;:!?" and value[-2] in {"'", '"'}:
        value = value[:-1]
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        value = value[1:-1]
    else:
        for quote in ("'", '"'):
            if value.endswith(quote) and value.count(quote) % 2:
                value = value[:-1]
            if value.startswith(quote) and value.count(quote) % 2:
                value = value[1:]
    return value or "."


def _resolve_path(raw):
    value = _clean_path_text(raw)
    return Path(os.path.expandvars(os.path.expanduser(value))).resolve()


def _confirm_command(command, cwd, callback=None):
    """Require a clear yes before a destructive action or shell command."""
    if callback:
        return bool(callback(command, cwd))
    try:
        answer = input(
            f"\nUltron requests approval for this action in {cwd}:\n  {command}\nAllow? [y/N] "
        ).strip().casefold()
    except (EOFError, KeyboardInterrupt):
        return False
    return answer in {"y", "yes"}


# ---------------------------------------------------------------------------
# Argument helpers
# ---------------------------------------------------------------------------

def _arg_text(args, key, default=""):
    value = args.get(key, default)
    if value is None:
        return default
    if isinstance(value, str):
        return value
    return str(value)


def _arg_int(args, key, default, minimum=None, maximum=None):
    try:
        value = int(args.get(key, default))
    except (TypeError, ValueError):
        value = default
    if minimum is not None:
        value = max(minimum, value)
    if maximum is not None:
        value = min(maximum, value)
    return value


def _arg_bool(args, key, default=False):
    value = args.get(key, default)
    if isinstance(value, str):
        return value.strip().casefold() in {"1", "true", "yes", "on"}
    return bool(value)


def _arg_list(args, key):
    value = args.get(key)
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("[") and text.endswith("]"):
            try:
                parsed = json.loads(text)
            except ValueError:
                try:
                    parsed = ast.literal_eval(text)
                except (ValueError, SyntaxError):
                    parsed = None
            if isinstance(parsed, (list, tuple)):
                return [str(item) for item in parsed if str(item).strip()]
        return [part.strip() for part in value.split(",") if part.strip()]
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value if str(item).strip()]
    return [str(value)]


def _path_arg(args, key="path", default="."):
    return _resolve_path(_arg_text(args, key, default) or default)


def _clip(text, limit=MAX_OUTPUT_CHARS, label="output"):
    text = text or ""
    if len(text) <= limit:
        return text
    head = int(limit * 0.6)
    tail = limit - head
    return (
        f"{text[:head]}\n… [{label} truncated: {len(text):,} characters total; "
        f"showing the first {head:,} and last {tail:,}] …\n{text[-tail:]}"
    )


def _clip_head(text, limit=MAX_OUTPUT_CHARS, label="file"):
    text = text or ""
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n… [{label} truncated at {limit:,} of {len(text):,} characters]"


def _human_size(size):
    value = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"


def _decode_text(data, path):
    if b"\x00" in data[:8192]:
        raise ValueError(f"{path} looks like a binary file, not UTF-8 text.")
    try:
        return data.decode("utf-8-sig"), ""
    except UnicodeDecodeError:
        return data.decode("utf-8", "replace"), "\n[note: file is not valid UTF-8; invalid bytes were replaced]"


def _read_text_file(path, max_bytes=MAX_FILE_BYTES):
    if not path.exists():
        raise ValueError(f"File not found: {path}")
    if path.is_dir():
        raise ValueError(f"{path} is a directory; use list_directory or tree.")
    try:
        with path.open("rb") as handle:
            data = handle.read(max_bytes + 1)
    except OSError as error:
        raise ValueError(f"Could not read {path}: {error}") from error
    truncated = len(data) > max_bytes
    if truncated:
        data = data[:max_bytes]
    text, note = _decode_text(data, path)
    if truncated:
        note += f"\n[note: file is larger than {max_bytes:,} bytes; only its first part was read]"
    return text, note


# ---------------------------------------------------------------------------
# Undo support
# ---------------------------------------------------------------------------

_EDIT_BACKUPS = []
_BACKUP_LOCK = threading.Lock()


def _record_backup(path):
    """Store the current bytes of a file before changing or deleting it."""
    try:
        if path.exists() and path.is_file() and path.stat().st_size <= BACKUP_BYTES:
            data = path.read_bytes()
        elif path.exists():
            return
        else:
            data = None
    except OSError:
        return
    with _BACKUP_LOCK:
        _EDIT_BACKUPS.append({"path": str(path), "data": data, "at": time.time()})
        del _EDIT_BACKUPS[:-BACKUP_LIMIT]


def backup_count():
    with _BACKUP_LOCK:
        return len(_EDIT_BACKUPS)


# ---------------------------------------------------------------------------
# Background process registry
# ---------------------------------------------------------------------------

_PROCESSES = {}
_PROCESS_LOCK = threading.Lock()
_PROCESS_IDS = itertools.count(1)


def background_process_count():
    with _PROCESS_LOCK:
        return sum(1 for entry in _PROCESSES.values() if entry["process"].poll() is None)


def _process_id(args):
    if args.get("id") in (None, ""):
        raise ValueError("A process id is required; use process_list to find one.")
    return _arg_int(args, "id", 0, 1)


def _terminate_tree(process):
    if process.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(process.pid)],
                capture_output=True,
                timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            try:
                process.terminate()
            except OSError:
                pass
        return
    try:
        os.killpg(os.getpgid(process.pid), signal.SIGTERM)
    except OSError:
        try:
            process.terminate()
        except OSError:
            pass
    try:
        process.wait(timeout=2)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(os.getpgid(process.pid), signal.SIGKILL)
    except OSError:
        try:
            process.kill()
        except OSError:
            pass


def _run_shell(command, cwd, timeout, cancel_event=None):
    if not cwd.exists():
        raise ValueError(f"Working directory does not exist: {cwd}")
    if not cwd.is_dir():
        raise ValueError(f"Working directory is not a directory: {cwd}")
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    try:
        process = subprocess.Popen(
            command,
            shell=True,
            cwd=cwd,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=os.name != "nt",
            creationflags=flags,
        )
    except OSError as error:
        raise ValueError(f"Could not start command: {error}") from error

    deadline = time.monotonic() + timeout
    output = ""
    while True:
        try:
            output, _ = process.communicate(timeout=0.2)
            break
        except subprocess.TimeoutExpired:
            if cancel_event and cancel_event.is_set():
                _terminate_tree(process)
                try:
                    process.communicate(timeout=2)
                except (subprocess.TimeoutExpired, ValueError):
                    pass
                raise AgentCancelled()
            if time.monotonic() >= deadline:
                _terminate_tree(process)
                try:
                    process.communicate(timeout=2)
                except (subprocess.TimeoutExpired, ValueError):
                    pass
                raise TimeoutError(f"Command exceeded the {timeout} second limit.")

    body = _clip(output or "", MAX_OUTPUT_CHARS, "command output") or "(no output)"
    return f"Exit code: {process.returncode}\n{body}"


# ---------------------------------------------------------------------------
# File tools
# ---------------------------------------------------------------------------

def _tool_list_directory(args, ctx):
    path = _path_arg(args)
    show_hidden = _arg_bool(args, "show_hidden", True)
    long_format = _arg_bool(args, "long", False)
    max_entries = _arg_int(args, "max_entries", 500, 1, 10_000)
    if not path.exists():
        raise ValueError(f"Path not found: {path}")
    if path.is_file():
        return f"{path} is a file ({_human_size(path.stat().st_size)}); use read_file to view it."
    rows = []
    truncated = False
    try:
        entries = sorted(path.iterdir(), key=lambda item: (not item.is_dir(), item.name.casefold()))
    except OSError as error:
        raise ValueError(f"Could not list {path}: {error}") from error
    for item in entries:
        if not show_hidden and item.name.startswith("."):
            continue
        if len(rows) >= max_entries:
            truncated = True
            break
        if item.is_symlink():
            kind = "[link]"
        elif item.is_dir():
            kind = "[dir] "
        else:
            kind = "[file]"
        detail = ""
        if long_format:
            try:
                info = item.stat()
                detail = f"  {_human_size(info.st_size):>9}  {time.strftime('%Y-%m-%d %H:%M', time.localtime(info.st_mtime))}"
            except OSError:
                detail = "  ?"
        rows.append(f"{kind} {item.name}{detail}")
    if truncated:
        rows.append(f"… [listing truncated at {max_entries} entries]")
    return "\n".join(rows) or "(empty directory)"


def _tool_tree(args, ctx):
    root = _path_arg(args)
    depth = _arg_int(args, "depth", 2, 1, 8)
    include_hidden = _arg_bool(args, "include_hidden", False)
    max_entries = _arg_int(args, "max_entries", 500, 1, 5000)
    if not root.exists():
        raise ValueError(f"Path not found: {root}")
    if root.is_file():
        return str(root)
    lines = [str(root)]
    state = {"count": 0, "truncated": False}

    def walk(directory, prefix, level):
        if state["count"] >= max_entries:
            state["truncated"] = True
            return
        try:
            entries = sorted(directory.iterdir(), key=lambda item: (item.is_file(), item.name.casefold()))
        except OSError as error:
            lines.append(f"{prefix}[cannot read: {error}]")
            return
        entries = [
            entry for entry in entries
            if entry.name not in SKIP_DIRS and (include_hidden or not entry.name.startswith("."))
        ]
        for position, entry in enumerate(entries):
            if state["count"] >= max_entries:
                state["truncated"] = True
                return
            last = position == len(entries) - 1
            connector = "└── " if last else "├── "
            if entry.is_symlink():
                try:
                    suffix = " -> " + os.readlink(entry)
                except OSError:
                    suffix = " -> ?"
            elif entry.is_dir():
                suffix = "/"
            else:
                suffix = ""
            lines.append(f"{prefix}{connector}{entry.name}{suffix}")
            state["count"] += 1
            if entry.is_dir() and not entry.is_symlink() and level < depth:
                walk(entry, prefix + ("    " if last else "│   "), level + 1)

    walk(root, "", 1)
    if state["truncated"]:
        lines.append(f"… [tree truncated at {max_entries} entries]")
    return "\n".join(lines)


def _tool_read_file(args, ctx):
    path = _path_arg(args)
    max_chars = _arg_int(args, "max_chars", 100_000, 1, 500_000)
    text, note = _read_text_file(path)
    start_line = args.get("start_line")
    end_line = args.get("end_line")
    if start_line is not None or end_line is not None:
        lines = text.splitlines()
        total = len(lines)
        start = max(1, _arg_int(args, "start_line", 1, 1, 10_000_000))
        end = max(start, _arg_int(args, "end_line", start + 199, 1, 10_000_000))
        if start > total:
            body = f"[line range starts after the end of the file; it has {total} lines]"
        else:
            selected = lines[start - 1:end]
            body = "\n".join(
                f"{number}: {line}" for number, line in enumerate(selected, start)
            )
            if end > total:
                note += f"\n[note: requested through line {end}, but the file has {total} lines]"
        rendered = body
    else:
        rendered = text
    if note:
        rendered = rendered.rstrip("\n") + note
    return _clip_head(rendered, max_chars, "file") or "(empty file)"


def _tool_read_files(args, ctx):
    paths = _arg_list(args, "paths")
    if not paths:
        raise ValueError("Provide at least one path in paths.")
    per_file = _arg_int(args, "max_chars_per_file", 40_000, 1, 200_000)
    chunks = []
    total = 0
    for raw in paths:
        path = _resolve_path(raw)
        try:
            text, note = _read_text_file(path)
            chunk = f"=== {path} ===\n{_clip_head(text, per_file, 'file')}{note}"
        except (OSError, ValueError) as error:
            chunk = f"=== {path} ===\n[error: {error}]"
        if total + len(chunk) > 250_000:
            chunks.append("… [combined output truncated]")
            break
        chunks.append(chunk)
        total += len(chunk)
    return "\n\n".join(chunks)


def _tool_write_file(args, ctx):
    path = _path_arg(args)
    content = args.get("content")
    content = "" if content is None else (content if isinstance(content, str) else str(content))
    append = _arg_bool(args, "append", False)
    create_parents = _arg_bool(args, "create_parents", True)
    if path.exists() and path.is_dir():
        raise ValueError(f"{path} is a directory.")
    if create_parents:
        path.parent.mkdir(parents=True, exist_ok=True)
    _record_backup(path)
    try:
        with path.open("a" if append else "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
    except OSError as error:
        raise ValueError(f"Could not write {path}: {error}") from error
    action = "Appended" if append else "Wrote"
    return f"{action} {len(content):,} characters to {path}"


def _tool_edit_file(args, ctx):
    path = _path_arg(args)
    old_text = args.get("old_text")
    new_text = args.get("new_text", "")
    if not isinstance(old_text, str) or not old_text:
        raise ValueError("old_text must be a non-empty string.")
    if not isinstance(new_text, str):
        new_text = "" if new_text is None else str(new_text)
    text, note = _read_text_file(path)
    replace_all = _arg_bool(args, "replace_all", False)
    use_regex = _arg_bool(args, "regex", False)

    if use_regex:
        flags = re.MULTILINE
        try:
            matches = len(re.findall(old_text, text, flags=flags))
        except re.error as error:
            raise ValueError(f"Invalid regular expression: {error}") from error
        if not matches:
            raise ValueError("The regular expression found no matches; the file was not changed.")
        if matches > 1 and not replace_all:
            raise ValueError(
                f"old_text matched {matches} times; provide a more specific pattern or set replace_all=true."
            )
        updated, count = re.subn(
            old_text, new_text, text, count=0 if replace_all else 1, flags=flags
        )
    else:
        matches = text.count(old_text)
        if not matches and "\r\n" in text and "\r\n" not in old_text:
            candidate = old_text.replace("\n", "\r\n")
            if text.count(candidate):
                old_text = candidate
                if "\r\n" not in new_text and "\n" in new_text:
                    new_text = new_text.replace("\n", "\r\n")
                matches = text.count(old_text)
        if not matches:
            raise ValueError("The exact old_text was not found; the file was not changed.")
        if matches > 1 and not replace_all:
            raise ValueError(
                f"old_text matched {matches} times; provide a more specific snippet or set replace_all=true."
            )
        updated = text.replace(old_text, new_text, -1 if replace_all else 1)
        count = matches if replace_all else 1

    _record_backup(path)
    try:
        with path.open("w", encoding="utf-8", newline="") as handle:
            handle.write(updated)
    except OSError as error:
        raise ValueError(f"Could not write {path}: {error}") from error
    return f"Updated {path} ({count} replacement(s)).{note}"


def _rg_lines(root, pattern, fixed=False, ignore_case=True, glob=None,
              include_hidden=True, max_results=100, timeout=30):
    if not pattern:
        raise ValueError("The search pattern cannot be empty.")
    command = ["rg", "-n", "--no-heading", "--color", "never"]
    if include_hidden:
        command.append("--hidden")
    for exclusion in EXCLUDE_GLOBS:
        command.extend(["--glob", exclusion])
    if fixed:
        command.append("-F")
    if ignore_case:
        command.append("-i")
    if glob:
        command.extend(["--glob", glob])
    command.extend(["-e", pattern, "--", str(root)])
    try:
        result = subprocess.run(command, text=True, capture_output=True, timeout=timeout)
    except FileNotFoundError:
        return _python_grep(
            root, pattern, fixed=fixed, ignore_case=ignore_case, glob=glob,
            include_hidden=include_hidden, max_results=max_results,
        )
    except subprocess.TimeoutExpired as error:
        raise TimeoutError(f"Search timed out after {timeout} seconds.") from error
    if result.returncode not in (0, 1):
        message = (result.stderr or result.stdout).strip()
        raise ValueError(f"Search failed: {message or 'ripgrep exited with an error'}")
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    if len(lines) > max_results:
        lines = lines[:max_results]
        lines.append(f"… [showing the first {max_results} matches]")
    return lines


def _python_grep(root, pattern, fixed=False, ignore_case=True, glob=None,
                 include_hidden=True, max_results=100):
    if fixed:
        needle = pattern.casefold() if ignore_case else pattern
        matcher = lambda line: needle in (line.casefold() if ignore_case else line)
    else:
        try:
            compiled = re.compile(pattern, re.IGNORECASE if ignore_case else 0)
        except re.error as error:
            raise ValueError(f"Invalid regular expression: {error}") from error
        matcher = compiled.search
    lines = []
    for file_path in _walk_files(root, include_hidden=include_hidden, max_files=5000):
        if glob and not (
            fnmatch.fnmatch(file_path.name, glob)
            or fnmatch.fnmatch(str(file_path), glob)
            or file_path.match(glob)
        ):
            continue
        try:
            data = file_path.read_bytes()
        except OSError:
            continue
        if b"\x00" in data[:8192]:
            continue
        text = data.decode("utf-8", "replace")
        for number, line in enumerate(text.splitlines(), 1):
            if matcher(line):
                lines.append(f"{file_path}:{number}:{line[:400]}")
                if len(lines) >= max_results:
                    lines.append(f"… [showing the first {max_results} matches]")
                    return lines
    return lines


def _tool_search_files(args, ctx):
    root = _path_arg(args)
    query = _arg_text(args, "query")
    if not query:
        raise ValueError("A search query is required.")
    lines = _rg_lines(
        root,
        query,
        fixed=_arg_bool(args, "literal", True),
        ignore_case=not _arg_bool(args, "case_sensitive", False),
        glob=_arg_text(args, "glob").strip() or None,
        include_hidden=_arg_bool(args, "include_hidden", True),
        max_results=_arg_int(args, "max_results", 100, 1, 1000),
    )
    return "\n".join(lines) or "No matches."


def _tool_find_files(args, ctx):
    root = _path_arg(args)
    pattern = _arg_text(args, "pattern", "*").strip() or "*"
    include_hidden = _arg_bool(args, "include_hidden", True)
    max_results = _arg_int(args, "max_results", 200, 1, 5000)
    if not root.exists():
        raise ValueError(f"Path not found: {root}")
    if root.is_file():
        return str(root) if fnmatch.fnmatch(root.name, pattern) else "No files found."

    command = ["rg", "--files", "--color", "never"]
    if include_hidden:
        command.append("--hidden")
    for exclusion in EXCLUDE_GLOBS:
        command.extend(["--glob", exclusion])
    command.extend(["--glob", pattern, "--", str(root)])
    try:
        result = subprocess.run(command, text=True, capture_output=True, timeout=30)
        files = [line for line in result.stdout.splitlines() if line]
    except (FileNotFoundError, subprocess.TimeoutExpired):
        files = [
            str(file_path) for file_path in _walk_files(
                root, include_hidden=include_hidden, max_files=max_results * 5
            )
            if fnmatch.fnmatch(file_path.name, pattern)
            or fnmatch.fnmatch(str(file_path), pattern)
            or file_path.match(pattern)
        ]
    files = sorted(files)
    if len(files) > max_results:
        files = files[:max_results] + [f"… [showing the first {max_results} files]"]
    return "\n".join(files) or "No files found."


def _tool_get_file_info(args, ctx):
    path = _path_arg(args)
    if not path.exists() and not path.is_symlink():
        raise ValueError(f"Path not found: {path}")
    try:
        info = path.stat()
    except OSError as error:
        raise ValueError(f"Could not inspect {path}: {error}") from error
    if path.is_symlink():
        kind = "symlink"
    elif path.is_dir():
        kind = "directory"
    elif path.is_file():
        kind = "file"
    else:
        kind = "special"
    lines = [
        f"Path: {path}",
        f"Type: {kind}",
        f"Size: {info.st_size:,} bytes ({_human_size(info.st_size)})",
        f"Modified: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(info.st_mtime))}",
        f"Created: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(info.st_ctime))}",
        f"Mode: {stat.filemode(info.st_mode)} ({oct(stat.S_IMODE(info.st_mode))})",
    ]
    if path.is_symlink():
        try:
            lines.append(f"Target: {os.readlink(path)}")
        except OSError:
            pass
    if path.is_file() and info.st_size <= 2_000_000:
        try:
            text, _ = _read_text_file(path, max_bytes=2_000_000)
            lines.append(f"Lines: {len(text.splitlines()):,}")
        except ValueError:
            lines.append("Lines: (binary file)")
    return "\n".join(lines)


def _tool_checksum_file(args, ctx):
    path = _path_arg(args)
    algorithm = _arg_text(args, "algorithm", "sha256").strip().lower() or "sha256"
    if not path.is_file():
        raise ValueError(f"Not a file: {path}")
    if algorithm not in hashlib.algorithms_available:
        raise ValueError(
            f"Unsupported hash algorithm: {algorithm}. Try sha256, sha1, md5, or blake2b."
        )
    digest = hashlib.new(algorithm)
    try:
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError as error:
        raise ValueError(f"Could not read {path}: {error}") from error
    return f"{algorithm} {digest.hexdigest()}  {path}"


def _tool_create_directory(args, ctx):
    path = _path_arg(args)
    parents = _arg_bool(args, "parents", True)
    existed = path.exists()
    if existed and not path.is_dir():
        raise ValueError(f"{path} already exists and is not a directory.")
    try:
        path.mkdir(parents=parents, exist_ok=True)
    except OSError as error:
        raise ValueError(f"Could not create directory {path}: {error}") from error
    return f"Directory already exists: {path}" if existed else f"Created directory {path}"


def _tool_move_file(args, ctx):
    source = _path_arg(args, "source")
    destination = _path_arg(args, "destination")
    overwrite = _arg_bool(args, "overwrite", False)
    if not source.exists() and not source.is_symlink():
        raise ValueError(f"Source not found: {source}")
    if destination.is_dir():
        destination = destination / source.name
    if destination.exists() or destination.is_symlink():
        if not overwrite:
            raise ValueError(
                f"Destination already exists: {destination}. Set overwrite=true to replace it."
            )
        if not _confirm_command(f"overwrite {destination}", source.parent, ctx.confirm_command):
            return "Move cancelled: the user denied permission to overwrite the destination."
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(destination))
    except OSError as error:
        raise ValueError(f"Could not move {source}: {error}") from error
    return f"Moved {source} -> {destination}"


def _tool_copy_file(args, ctx):
    source = _path_arg(args, "source")
    destination = _path_arg(args, "destination")
    overwrite = _arg_bool(args, "overwrite", False)
    recursive = _arg_bool(args, "recursive", False)
    if not source.exists():
        raise ValueError(f"Source not found: {source}")
    if source.is_dir() and not recursive:
        raise ValueError(f"{source} is a directory; set recursive=true to copy it.")
    if destination.is_dir() and source.is_file():
        destination = destination / source.name
    if (destination.exists() or destination.is_symlink()) and not overwrite:
        raise ValueError(
            f"Destination already exists: {destination}. Set overwrite=true to replace it."
        )
    if destination.exists() and overwrite:
        if not _confirm_command(f"overwrite {destination}", source.parent, ctx.confirm_command):
            return "Copy cancelled: the user denied permission to overwrite the destination."
        if recursive and source.is_dir() and destination.is_dir():
            shutil.rmtree(destination)
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(source, destination)
        else:
            shutil.copy2(source, destination)
    except OSError as error:
        raise ValueError(f"Could not copy {source}: {error}") from error
    return f"Copied {source} -> {destination}"


def _tool_delete_file(args, ctx):
    path = _path_arg(args)
    missing_ok = _arg_bool(args, "missing_ok", False)
    if not path.exists() and not path.is_symlink():
        if missing_ok:
            return f"File already absent: {path}"
        raise ValueError(f"File not found: {path}")
    if path.is_dir() and not path.is_symlink():
        raise ValueError(f"{path} is a directory; use delete_directory.")
    if not _confirm_command(f"delete file {path}", path.parent, ctx.confirm_command):
        return "Delete cancelled: the user denied permission."
    _record_backup(path)
    try:
        path.unlink()
    except OSError as error:
        raise ValueError(f"Could not delete {path}: {error}") from error
    return f"Deleted file {path}"


def _tool_delete_directory(args, ctx):
    path = _path_arg(args)
    recursive = _arg_bool(args, "recursive", False)
    if not path.exists():
        raise ValueError(f"Directory not found: {path}")
    if not path.is_dir() or path.is_symlink():
        raise ValueError(f"Not a directory: {path}")
    if not _confirm_command(
        f"delete directory {path}{' recursively' if recursive else ''}",
        path.parent,
        ctx.confirm_command,
    ):
        return "Delete cancelled: the user denied permission."
    try:
        if recursive:
            shutil.rmtree(path)
        else:
            path.rmdir()
    except OSError as error:
        raise ValueError(
            f"Could not delete {path}: {error}. If it is not empty, set recursive=true."
        ) from error
    return f"Deleted directory {path}"


def _tool_diff_files(args, ctx):
    path_a = _path_arg(args, "path_a")
    path_b = _path_arg(args, "path_b")
    context_lines = _arg_int(args, "context", 3, 0, 20)
    left, _ = _read_text_file(path_a)
    right, _ = _read_text_file(path_b)
    diff = list(difflib.unified_diff(
        left.splitlines(),
        right.splitlines(),
        fromfile=str(path_a),
        tofile=str(path_b),
        lineterm="",
        n=context_lines,
    ))
    if not diff:
        return f"No differences between {path_a} and {path_b}."
    return _clip("\n".join(diff), MAX_OUTPUT_CHARS, "diff")


# ---------------------------------------------------------------------------
# Git tools
# ---------------------------------------------------------------------------

def _git(cwd, arguments, timeout=60):
    if not cwd.exists():
        raise ValueError(f"Path not found: {cwd}")
    try:
        result = subprocess.run(
            ["git", *arguments],
            cwd=cwd,
            text=True,
            capture_output=True,
            timeout=timeout,
        )
    except FileNotFoundError as error:
        raise ValueError("Git is not installed or is not on PATH.") from error
    except subprocess.TimeoutExpired as error:
        raise TimeoutError(f"git {arguments[0]} timed out after {timeout} seconds.") from error
    output = (result.stdout or "").rstrip()
    error = (result.stderr or "").strip()
    combined = output or error
    if result.returncode != 0:
        raise ValueError(combined or f"git exited with code {result.returncode}.")
    return combined


def _git_needs_approval(action, cwd, ctx):
    return _confirm_command(action, cwd, ctx.confirm_command)


def _git_ref(value, default="HEAD"):
    ref = (value or default).strip() or default
    if ref.startswith("-") or "\n" in ref:
        raise ValueError("Git refs must not start with a hyphen or contain newlines.")
    return ref


def _tool_git_status(args, ctx):
    cwd = _path_arg(args)
    return _git(cwd, ["status", "--short", "--branch", "--untracked-files=all"]) or "Working tree clean."


def _tool_git_diff(args, ctx):
    cwd = _path_arg(args)
    command = ["diff", "--no-ext-diff"]
    if _arg_bool(args, "staged", False):
        command.append("--cached")
    ref = _arg_text(args, "ref").strip()
    if ref:
        command.append(_git_ref(ref))
    if _arg_bool(args, "stat", False):
        command.append("--stat")
    if _arg_bool(args, "name_only", False):
        command.append("--name-only")
    files = _arg_list(args, "files")
    if files:
        command.extend(["--", *files])
    return _git(cwd, command) or "No changes."


def _tool_git_log(args, ctx):
    cwd = _path_arg(args)
    limit = _arg_int(args, "limit", 10, 1, 100)
    command = ["log", f"-{limit}", "--oneline", "--decorate"]
    if _arg_bool(args, "all", False):
        command.append("--all")
    grep = _arg_text(args, "grep").strip()
    if grep:
        command.extend(["--grep", grep])
    files = _arg_list(args, "files")
    if files:
        command.extend(["--", *files])
    return _git(cwd, command) or "No commits found."


def _tool_git_show(args, ctx):
    cwd = _path_arg(args)
    ref = _git_ref(_arg_text(args, "ref"))
    command = ["show", "--no-ext-diff", "--format=fuller"]
    if _arg_bool(args, "stat", True):
        command.append("--stat")
    command.append("--patch")
    command.append(ref)
    file_filter = _arg_text(args, "file").strip()
    if file_filter:
        command.extend(["--", file_filter])
    return _clip(_git(cwd, command), MAX_OUTPUT_CHARS, "git show") or "No output."


def _tool_git_branch(args, ctx):
    cwd = _path_arg(args)
    action = _arg_text(args, "action", "list").strip() or "list"
    name = _arg_text(args, "name").strip()
    if action == "list":
        return _git(cwd, ["branch", "--all", "--no-color"]) or "No branches."
    if action == "current":
        return _git(cwd, ["branch", "--show-current"]) or "Detached HEAD."
    if action not in {"create", "switch", "delete"}:
        raise ValueError("Git branch action must be list, current, create, switch, or delete.")
    if not name or name.startswith("-"):
        raise ValueError("A valid branch name is required.")
    if action == "create":
        if not _git_needs_approval(f"git switch -c {name}", cwd, ctx):
            return "Command not run: the user denied permission."
        try:
            return _git(cwd, ["switch", "-c", name])
        except ValueError as error:
            if "unknown subcommand" in str(error).casefold() or "not a git command" in str(error).casefold():
                return _git(cwd, ["checkout", "-b", name])
            raise
    if action == "switch":
        if not _git_needs_approval(f"git switch {name}", cwd, ctx):
            return "Command not run: the user denied permission."
        try:
            return _git(cwd, ["switch", name])
        except ValueError as error:
            if "unknown subcommand" in str(error).casefold() or "not a git command" in str(error).casefold():
                return _git(cwd, ["checkout", name])
            raise
    force = _arg_bool(args, "force", False)
    if not _git_needs_approval(f"git branch {'-D' if force else '-d'} {name}", cwd, ctx):
        return "Command not run: the user denied permission."
    return _git(cwd, ["branch", "-D" if force else "-d", name])


def _tool_git_stage(args, ctx):
    cwd = _path_arg(args)
    if _arg_bool(args, "all", False):
        action = "git add -A"
        if not _git_needs_approval(action, cwd, ctx):
            return "Command not run: the user denied permission."
        _git(cwd, ["add", "-A"])
        return "Staged all changes."
    paths = _arg_list(args, "paths")
    if not paths:
        raise ValueError("Provide at least one path to stage, or set all=true.")
    action = "git add -- " + " ".join(shlex.quote(path) for path in paths)
    if not _git_needs_approval(action, cwd, ctx):
        return "Command not run: the user denied permission."
    output = _git(cwd, ["add", "--", *paths])
    return output or f"Staged {len(paths)} path(s)."


def _tool_git_unstage(args, ctx):
    cwd = _path_arg(args)
    paths = _arg_list(args, "paths")
    if not paths:
        if not _git_needs_approval("git reset", cwd, ctx):
            return "Command not run: the user denied permission."
        output = _git(cwd, ["reset"])
        return output or "Unstaged all changes."
    if not _git_needs_approval("git restore --staged -- " + " ".join(paths), cwd, ctx):
        return "Command not run: the user denied permission."
    output = _git(cwd, ["restore", "--staged", "--", *paths])
    return output or f"Unstaged {len(paths)} path(s)."


def _tool_git_commit(args, ctx):
    cwd = _path_arg(args)
    message = _arg_text(args, "message").strip()
    if not message:
        raise ValueError("A commit message is required.")
    command = ["commit", "-m", message]
    if _arg_bool(args, "amend", False):
        command.append("--amend")
    if _arg_bool(args, "all", False):
        command.append("--all")
    action = "git " + " ".join(shlex.quote(part) for part in command)
    if not _git_needs_approval(action, cwd, ctx):
        return "Command not run: the user denied permission."
    return _git(cwd, command)


def _tool_git_restore(args, ctx):
    cwd = _path_arg(args)
    paths = _arg_list(args, "paths")
    if not paths:
        raise ValueError("Provide at least one path to restore.")
    if _arg_bool(args, "staged", False):
        action = "git restore --staged -- " + " ".join(paths)
        if not _git_needs_approval(action, cwd, ctx):
            return "Command not run: the user denied permission."
        return _git(cwd, ["restore", "--staged", "--", *paths]) or "Restored staged paths."
    ref = _git_ref(_arg_text(args, "ref"), "HEAD")
    action = f"git restore --source={ref} -- " + " ".join(paths)
    if not _git_needs_approval(action, cwd, ctx):
        return "Command not run: the user denied permission."
    return _git(cwd, ["restore", f"--source={ref}", "--", *paths]) or "Restored working tree paths."


def _tool_git_stash(args, ctx):
    cwd = _path_arg(args)
    action = _arg_text(args, "action", "list").strip() or "list"
    if action == "list":
        return _git(cwd, ["stash", "list"]) or "No stashes."
    if action == "show":
        ref = _git_ref(_arg_text(args, "ref"), "stash@{0}")
        return _clip(_git(cwd, ["stash", "show", "--patch", ref]), MAX_OUTPUT_CHARS, "stash") or "Empty stash."
    if action not in {"push", "pop", "apply", "drop"}:
        raise ValueError("Git stash action must be list, show, push, pop, apply, or drop.")
    ref = _git_ref(_arg_text(args, "ref"), "stash@{0}")
    if action in {"pop", "apply", "drop"}:
        if not _git_needs_approval(f"git stash {action} {ref}", cwd, ctx):
            return "Command not run: the user denied permission."
        return _git(cwd, ["stash", action, ref]) or f"Stash {action} completed."
    command = ["stash", "push"]
    if _arg_bool(args, "include_untracked", False):
        command.append("--include-untracked")
    message = _arg_text(args, "message").strip()
    if message:
        command.extend(["-m", message])
    if not _git_needs_approval("git stash push", cwd, ctx):
        return "Command not run: the user denied permission."
    return _git(cwd, command) or "Stashed current changes."


def _tool_git_blame(args, ctx):
    cwd = _path_arg(args)
    raw_file = _arg_text(args, "file").strip()
    if not raw_file:
        raise ValueError("A file path is required for git_blame.")
    file_path = Path(_clean_path_text(raw_file))
    if not file_path.is_absolute():
        file_path = cwd / file_path
    if not file_path.exists():
        raise ValueError(f"File not found: {file_path}")
    command = ["blame", "--date=short"]
    ref = _arg_text(args, "ref").strip()
    if ref:
        command.append(_git_ref(ref))
    if args.get("start_line") is not None or args.get("end_line") is not None:
        start = _arg_int(args, "start_line", 1, 1, 10_000_000)
        end = _arg_int(args, "end_line", start, start, 10_000_000)
        command.extend(["-L", f"{start},{end}"])
    command.extend(["--", str(file_path)])
    return _clip(_git(cwd, command), MAX_OUTPUT_CHARS, "git blame") or "No blame output."


def _tool_git_remote(args, ctx):
    cwd = _path_arg(args)
    return _git(cwd, ["remote", "-v"]) or "No remotes configured."


def _tool_git_fetch(args, ctx):
    cwd = _path_arg(args)
    command = ["fetch"]
    if _arg_bool(args, "all", False):
        command.append("--all")
    if _arg_bool(args, "prune", False):
        command.append("--prune")
    remote = _arg_text(args, "remote").strip()
    if remote:
        if remote.startswith("-"):
            raise ValueError("Remote names must not start with a hyphen.")
        command.append(remote)
    if not _git_needs_approval("git " + " ".join(command), cwd, ctx):
        return "Command not run: the user denied permission."
    return _git(cwd, command, timeout=180) or "Fetch completed."


def _tool_git_pull(args, ctx):
    cwd = _path_arg(args)
    command = ["pull"]
    if _arg_bool(args, "rebase", False):
        command.append("--rebase")
    remote = _arg_text(args, "remote").strip()
    branch = _arg_text(args, "branch").strip()
    if remote.startswith("-") or branch.startswith("-"):
        raise ValueError("Remote and branch names must not start with a hyphen.")
    if remote:
        command.append(remote)
    if branch:
        if not remote:
            command.append("origin")
        command.append(branch)
    if not _git_needs_approval("git " + " ".join(command), cwd, ctx):
        return "Command not run: the user denied permission."
    return _git(cwd, command, timeout=180) or "Pull completed."


def _tool_git_push(args, ctx):
    cwd = _path_arg(args)
    command = ["push"]
    if _arg_bool(args, "force", False):
        command.append("--force-with-lease")
    if _arg_bool(args, "set_upstream", False):
        command.append("-u")
    remote = _arg_text(args, "remote").strip()
    branch = _arg_text(args, "branch").strip()
    if remote.startswith("-") or branch.startswith("-"):
        raise ValueError("Remote and branch names must not start with a hyphen.")
    if remote:
        command.append(remote)
    if branch:
        if not remote:
            command.append("origin")
        command.append(branch)
    if not _git_needs_approval("git " + " ".join(command), cwd, ctx):
        return "Command not run: the user denied permission."
    return _git(cwd, command, timeout=180) or "Push completed."


def _tool_git_tag(args, ctx):
    cwd = _path_arg(args)
    action = _arg_text(args, "action", "list").strip() or "list"
    if action == "list":
        return _git(cwd, ["tag", "--list"]) or "No tags."
    name = _arg_text(args, "name").strip()
    if not name or name.startswith("-") or any(character.isspace() for character in name):
        raise ValueError("A valid tag name is required.")
    if action == "create":
        command = ["tag"]
        message = _arg_text(args, "message").strip()
        if message:
            command.extend(["-a", name, "-m", message])
        else:
            command.append(name)
        if not _git_needs_approval("git " + " ".join(command), cwd, ctx):
            return "Command not run: the user denied permission."
        return _git(cwd, command) or f"Created tag {name}."
    if action == "delete":
        if not _git_needs_approval(f"git tag -d {name}", cwd, ctx):
            return "Command not run: the user denied permission."
        return _git(cwd, ["tag", "-d", name])
    raise ValueError("Git tag action must be list, create, or delete.")


def _tool_git_merge(args, ctx):
    cwd = _path_arg(args)
    branch = _arg_text(args, "branch").strip()
    if not branch or branch.startswith("-"):
        raise ValueError("A branch name is required.")
    command = ["merge"]
    if _arg_bool(args, "no_ff", False):
        command.append("--no-ff")
    message = _arg_text(args, "message").strip()
    if message:
        command.extend(["-m", message])
    command.append(branch)
    if not _git_needs_approval("git " + " ".join(command), cwd, ctx):
        return "Command not run: the user denied permission."
    return _git(cwd, command, timeout=180) or "Merge completed."


# ---------------------------------------------------------------------------
# Shell and system tools
# ---------------------------------------------------------------------------

def _tool_run_command(args, ctx):
    command = _arg_text(args, "command").strip()
    if not command:
        raise ValueError("A command is required.")
    cwd = _path_arg(args, "cwd", ".")
    timeout = _arg_int(args, "timeout", DEFAULT_COMMAND_TIMEOUT, 1, MAX_COMMAND_TIMEOUT)
    if not _confirm_command(command, cwd, ctx.confirm_command):
        return "Command not run: the user denied permission. Do not retry it unless the user asks again."
    return _run_shell(command, cwd, timeout, ctx.cancel_event)


def _tool_start_process(args, ctx):
    command = _arg_text(args, "command").strip()
    if not command:
        raise ValueError("A command is required.")
    cwd = _path_arg(args, "cwd", ".")
    if not cwd.exists() or not cwd.is_dir():
        raise ValueError(f"Working directory does not exist: {cwd}")
    if not _confirm_command(command, cwd, ctx.confirm_command):
        return "Command not started: the user denied permission."
    log = tempfile.NamedTemporaryFile(prefix="ultron-agent-", suffix=".log", delete=False)
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    try:
        process = subprocess.Popen(
            command,
            shell=True,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=os.name != "nt",
            creationflags=flags,
        )
    except OSError as error:
        log.close()
        try:
            os.unlink(log.name)
        except OSError:
            pass
        raise ValueError(f"Could not start process: {error}") from error
    finally:
        try:
            log.close()
        except OSError:
            pass
    identifier = next(_PROCESS_IDS)
    with _PROCESS_LOCK:
        _PROCESSES[identifier] = {
            "process": process,
            "command": command,
            "cwd": str(cwd),
            "log": log.name,
            "started": time.time(),
        }
    return (
        f"Started process {identifier} (pid {process.pid}) in {cwd}.\n"
        f"Log: {log.name}\nUse process_status or stop_process with id {identifier}."
    )


def _tool_process_status(args, ctx):
    identifier = _process_id(args)
    max_chars = _arg_int(args, "max_chars", 4000, 1, 50_000)
    with _PROCESS_LOCK:
        entry = _PROCESSES.get(identifier)
    if not entry:
        raise ValueError(f"No process with id {identifier}. Use process_list to see tracked processes.")
    process = entry["process"]
    code = process.poll()
    state = "running" if code is None else f"exited with code {code}"
    elapsed = int(time.time() - entry["started"])
    tail = _read_log_tail(entry["log"], max_chars)
    return (
        f"Process {identifier} (pid {process.pid}) is {state} after {elapsed}s.\n"
        f"Command: {entry['command']}\nWorking directory: {entry['cwd']}\n"
        f"Log: {entry['log']}\n--- recent output ---\n{tail or '(no output yet)'}"
    )


def _tool_process_list(args, ctx):
    with _PROCESS_LOCK:
        entries = list(_PROCESSES.items())
    if not entries:
        return "No background processes were started by Ultron in this session."
    rows = []
    for identifier, entry in sorted(entries):
        process = entry["process"]
        code = process.poll()
        state = "running" if code is None else f"exited ({code})"
        elapsed = int(time.time() - entry["started"])
        rows.append(f"{identifier}: {state}, {elapsed}s, pid {process.pid}, {entry['command']}")
    return "\n".join(rows)


def _tool_stop_process(args, ctx):
    identifier = _process_id(args)
    with _PROCESS_LOCK:
        entry = _PROCESSES.get(identifier)
    if not entry:
        raise ValueError(f"No process with id {identifier}.")
    process = entry["process"]
    if process.poll() is not None:
        return f"Process {identifier} already exited with code {process.returncode}."
    if not _confirm_command(f"stop process {identifier} (pid {process.pid})", Path(entry["cwd"]), ctx.confirm_command):
        return "Stop cancelled: the user denied permission."
    _terminate_tree(process)
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        pass
    return f"Stopped process {identifier} (pid {process.pid})."


def _read_log_tail(path, max_chars):
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - max_chars))
            data = handle.read(max_chars)
        return data.decode("utf-8", "replace")
    except OSError:
        return ""


def _memory_total():
    try:
        pages = os.sysconf("SC_PHYS_PAGES")
        page_size = os.sysconf("SC_PAGE_SIZE")
        return pages * page_size
    except (AttributeError, OSError, ValueError):
        pass
    try:
        with open("/proc/meminfo", encoding="utf-8") as handle:
            match = re.search(r"^MemTotal:\s+(\d+)\s+kB", handle.read(), re.MULTILINE)
        if match:
            return int(match.group(1)) * 1024
    except OSError:
        pass
    return None


def _tool_system_info(args, ctx):
    cwd = _path_arg(args)
    lines = [
        f"OS: {platform.system()} {platform.release()}",
        f"Version: {platform.version()}",
        f"Machine: {platform.machine()}",
        f"Python: {platform.python_version()} ({sys.executable})",
        f"Working directory: {cwd}",
        f"User: {os.environ.get('USER') or os.environ.get('USERNAME') or '?'}",
        f"CPU cores: {os.cpu_count() or '?'}",
    ]
    memory = _memory_total()
    if memory:
        lines.append(f"Memory: {_human_size(memory)}")
    try:
        usage = shutil.disk_usage(cwd)
        lines.append(
            f"Disk at working directory: {_human_size(usage.free)} free of {_human_size(usage.total)}"
        )
    except OSError:
        pass
    return "\n".join(lines)


def _tool_disk_usage(args, ctx):
    path = _path_arg(args)
    if not path.exists():
        raise ValueError(f"Path not found: {path}")
    try:
        usage = shutil.disk_usage(path)
    except OSError as error:
        raise ValueError(f"Could not read disk usage for {path}: {error}") from error
    percent = (usage.used / usage.total * 100) if usage.total else 0
    return (
        f"Disk usage for {path}:\n"
        f"Total: {_human_size(usage.total)}\n"
        f"Used:  {_human_size(usage.used)} ({percent:.1f}%)\n"
        f"Free:  {_human_size(usage.free)}"
    )


def _looks_secret(name):
    return bool(re.search(r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|AUTH)", name, re.IGNORECASE))


def _tool_environment_info(args, ctx):
    name = _arg_text(args, "name").strip()
    reveal = _arg_bool(args, "reveal", False)
    if name:
        if name not in os.environ:
            return f"{name} is not set."
        value = os.environ[name]
        if not reveal and _looks_secret(name):
            visible = value[:2] if len(value) > 6 else ""
            value = f"{visible}… ({len(value)} characters hidden)"
        return f"{name}={value}"
    names = sorted(os.environ)
    return (
        f"{len(names)} environment variable names (values hidden):\n"
        + "\n".join(names[:300])
        + ("\n… [more variables not shown]" if len(names) > 300 else "")
    )


def _tool_which_command(args, ctx):
    command = _arg_text(args, "command").strip()
    if not command:
        raise ValueError("A command name is required.")
    path = shutil.which(command)
    if not path:
        return f"{command} was not found on PATH."
    result = f"{command} -> {path}"
    if _arg_bool(args, "version", False):
        for flag in ("--version", "-V", "-v"):
            try:
                completed = subprocess.run(
                    [path, flag], capture_output=True, text=True, timeout=4
                )
            except (OSError, subprocess.TimeoutExpired):
                continue
            text = (completed.stdout or completed.stderr).strip()
            if text:
                result += "\n" + text.splitlines()[0]
                break
    return result


# ---------------------------------------------------------------------------
# Web tools
# ---------------------------------------------------------------------------

def _tool_web_search(args, ctx):
    query = _arg_text(args, "query").strip()
    if not query:
        raise ValueError("A search query is required.")
    max_results = _arg_int(args, "max_results", 5, 1, 10)
    result = web_search.search(query, max_results=max_results)
    if not result.get("ok"):
        return result.get("error") or "Web search returned no results."
    blocks = []
    for item in result.get("results", []):
        blocks.append(
            f"{item.get('title') or item.get('url')}\n{item.get('url', '')}\n{item.get('snippet', '')}".strip()
        )
    return _clip("\n\n".join(blocks), 30_000, "search results") or "No results."


def _tool_fetch_webpage(args, ctx):
    url = _arg_text(args, "url").strip()
    if not url:
        raise ValueError("A URL is required.")
    max_chars = _arg_int(args, "max_chars", 12_000, 500, 100_000)
    result = web_search.fetch_page_text(url, max_chars=max_chars)
    return result.get("text") if result.get("ok") else result.get("error", "Could not read webpage.")


def _tool_http_request(args, ctx):
    url = _arg_text(args, "url").strip()
    if not url:
        raise ValueError("A URL is required.")
    parsed = urlparse.urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("URL must be a valid http:// or https:// address.")
    method = _arg_text(args, "method", "GET").strip().upper() or "GET"
    if method not in {"GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE"}:
        raise ValueError("Unsupported HTTP method.")
    headers = args.get("headers") or {}
    if not isinstance(headers, dict):
        raise ValueError("headers must be an object of header names and values.")
    headers = {str(key): str(value) for key, value in headers.items()}
    body = args.get("body")
    json_body = args.get("json_body")
    data = None
    if json_body is not None and body is not None:
        raise ValueError("Provide either body or json_body, not both.")
    if json_body is not None:
        data = json.dumps(json_body).encode("utf-8")
        headers.setdefault("Content-Type", "application/json")
    elif body is not None:
        data = str(body).encode("utf-8")
    if method not in {"GET", "HEAD", "OPTIONS"}:
        if not _confirm_command(f"{method} {url}", Path.cwd(), ctx.confirm_command):
            return "Request not sent: the user denied permission."
    timeout = _arg_int(args, "timeout", 20, 1, 120)
    max_chars = _arg_int(args, "max_chars", 20_000, 500, 200_000)
    request = urlrequest.Request(url, data=data, headers=headers, method=method)
    try:
        with urlrequest.urlopen(request, timeout=timeout) as response:
            status = getattr(response, "status", 200)
            reason = getattr(response, "reason", "") or ""
            content_type = response.headers.get("Content-Type", "")
            raw = response.read(1_000_000)
    except HTTPError as error:
        status = error.code
        reason = error.reason or ""
        content_type = error.headers.get("Content-Type", "") if error.headers else ""
        try:
            raw = error.read(1_000_000)
        except OSError:
            raw = b""
    except (URLError, TimeoutError, OSError) as error:
        return f"Request failed: {error}"
    text = raw.decode("utf-8", "replace")
    return (
        f"HTTP {status} {reason} ({content_type or 'unknown content type'})\n"
        f"{_clip_head(text, max_chars, 'response body') or '(empty body)'}"
    )


def _tool_download_file(args, ctx):
    url = _arg_text(args, "url").strip()
    if not url:
        raise ValueError("A URL is required.")
    parsed = urlparse.urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("URL must be a valid http:// or https:// address.")
    target = _path_arg(args, "path")
    overwrite = _arg_bool(args, "overwrite", False)
    max_bytes = _arg_int(args, "max_bytes", 50_000_000, 1, 500_000_000)
    if target.exists():
        if target.is_dir():
            raise ValueError(f"{target} is a directory.")
        if not overwrite:
            raise ValueError(f"Destination already exists: {target}. Set overwrite=true to replace it.")
        if not _confirm_command(f"overwrite {target}", target.parent, ctx.confirm_command):
            return "Download cancelled: the user denied permission to overwrite the destination."
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with urlrequest.urlopen(url, timeout=60) as response:
            with tempfile.NamedTemporaryFile(
                dir=target.parent, prefix=target.name + ".", suffix=".part", delete=False
            ) as handle:
                temporary = Path(handle.name)
                written = 0
                while True:
                    chunk = response.read(65536)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > max_bytes:
                        raise ValueError(f"Download exceeded the {max_bytes:,} byte limit.")
                    handle.write(chunk)
        os.replace(temporary, target)
        temporary = None
    except (HTTPError, URLError, TimeoutError, OSError) as error:
        raise ValueError(f"Download failed: {error}") from error
    finally:
        if temporary is not None:
            try:
                temporary.unlink()
            except OSError:
                pass
    return f"Downloaded {_human_size(written)} to {target}"


# ---------------------------------------------------------------------------
# Project inspection tools
# ---------------------------------------------------------------------------

def _walk_files(root, include_hidden=False, max_files=5000):
    if not root.exists():
        return
    if root.is_file():
        yield root
        return
    count = 0
    for directory, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            name for name in dirnames
            if name not in SKIP_DIRS and (include_hidden or not name.startswith("."))
        )
        for name in sorted(filenames):
            if not include_hidden and name.startswith("."):
                continue
            yield Path(directory) / name
            count += 1
            if count >= max_files:
                return


def _detect_test_command(root):
    package = root / "package.json"
    if package.is_file():
        try:
            data = json.loads(package.read_text(encoding="utf-8", errors="replace"))
            if (data.get("scripts") or {}).get("test"):
                return "npm test"
        except (OSError, ValueError):
            pass
    if (root / "go.mod").is_file():
        return "go test ./..."
    if (root / "Cargo.toml").is_file():
        return "cargo test"
    python_markers = ("pytest.ini", "tox.ini", "conftest.py")
    wants_pytest = any((root / marker).exists() for marker in python_markers)
    if not wants_pytest and (root / "pyproject.toml").is_file():
        try:
            wants_pytest = "pytest" in (root / "pyproject.toml").read_text(
                encoding="utf-8", errors="replace"
            ).casefold()
        except OSError:
            wants_pytest = False
    if wants_pytest:
        return "python -m pytest -q"
    if (root / "tests").is_dir():
        return "python -m unittest discover -s tests -q"
    if any(root.glob("test_*.py")) or any(root.glob("*_test.py")):
        return "python -m unittest discover -q"
    if (root / "Makefile").is_file():
        try:
            if re.search(r"^test:", (root / "Makefile").read_text(encoding="utf-8", errors="replace"), re.MULTILINE):
                return "make test"
        except OSError:
            pass
    return None


def _tool_project_overview(args, ctx):
    root = _path_arg(args)
    if not root.exists() or not root.is_dir():
        raise ValueError(f"Project directory not found: {root}")
    files = list(_walk_files(root, include_hidden=False, max_files=5000))
    by_extension = {}
    total_bytes = 0
    for file_path in files:
        extension = file_path.suffix.lower() or "(no extension)"
        by_extension[extension] = by_extension.get(extension, 0) + 1
        try:
            total_bytes += file_path.stat().st_size
        except OSError:
            pass
    lines = [
        f"Project overview: {root}",
        f"Files: {len(files):,} · Size: {_human_size(total_bytes)}",
        f"Git repository: {'yes' if (root / '.git').exists() else 'no'}",
    ]
    manifests = [name for name in MANIFEST_FILES if (root / name).exists()]
    if manifests:
        lines.append("Manifests: " + ", ".join(manifests))
    top_extensions = sorted(by_extension.items(), key=lambda item: (-item[1], item[0]))[:12]
    if top_extensions:
        lines.append("File types: " + ", ".join(f"{name} ({count})" for name, count in top_extensions))
    try:
        entries = sorted(root.iterdir(), key=lambda item: (item.is_file(), item.name.casefold()))[:30]
        lines.append("Top level: " + ", ".join(entry.name + ("/" if entry.is_dir() else "") for entry in entries))
    except OSError:
        pass
    package = root / "package.json"
    if package.is_file():
        try:
            data = json.loads(package.read_text(encoding="utf-8", errors="replace"))
            scripts = data.get("scripts") or {}
            if scripts:
                lines.append("npm scripts: " + ", ".join(str(name) for name in list(scripts)[:15]))
        except (OSError, ValueError):
            pass
    test_command = _detect_test_command(root)
    if test_command:
        lines.append(f"Suggested test command: {test_command}")
    return "\n".join(lines)


def _tool_find_todos(args, ctx):
    root = _path_arg(args)
    tags = _arg_list(args, "tags") or ["TODO", "FIXME", "HACK", "XXX", "BUG"]
    pattern = r"\b(?:" + "|".join(re.escape(tag) for tag in tags) + r")\b"
    max_results = _arg_int(args, "max_results", 100, 1, 1000)
    lines = _rg_lines(
        root, pattern, fixed=False, ignore_case=True,
        include_hidden=False, max_results=max_results,
    )
    return "\n".join(lines) or "No TODO-style comments found."


def _tool_code_stats(args, ctx):
    root = _path_arg(args)
    if not root.exists():
        raise ValueError(f"Path not found: {root}")
    max_files = _arg_int(args, "max_files", 5000, 1, 20_000)
    by_extension = {}
    total_files = total_lines = total_bytes = 0
    for file_path in _walk_files(root, include_hidden=False, max_files=max_files):
        try:
            size = file_path.stat().st_size
        except OSError:
            continue
        total_files += 1
        total_bytes += size
        extension = file_path.suffix.lower() or "(no extension)"
        bucket = by_extension.setdefault(extension, {"files": 0, "lines": 0, "bytes": 0})
        bucket["files"] += 1
        bucket["bytes"] += size
        if extension in TEXT_EXTENSIONS and size <= 2_000_000:
            try:
                data = file_path.read_bytes()
                if b"\x00" not in data[:8192]:
                    lines = data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)
                    bucket["lines"] += lines
                    total_lines += lines
            except OSError:
                pass
    if not by_extension:
        return "No files found."
    rows = ["Files by type (lines counted for text files):"]
    for extension, bucket in sorted(
        by_extension.items(), key=lambda item: (-item[1]["lines"], -item[1]["files"], item[0])
    )[:25]:
        rows.append(
            f"{extension:<16} {bucket['files']:>6} files {bucket['lines']:>9} lines {_human_size(bucket['bytes']):>10}"
        )
    rows.append(
        f"{'total':<16} {total_files:>6} files {total_lines:>9} lines {_human_size(total_bytes):>10}"
    )
    return "\n".join(rows)


def _tool_python_check(args, ctx):
    raw_paths = _arg_list(args, "paths")
    single = _arg_text(args, "path").strip()
    if single:
        raw_paths.append(single)
    if not raw_paths:
        raw_paths = ["."]
    files = []
    for raw in raw_paths:
        path = _resolve_path(raw)
        if not path.exists():
            raise ValueError(f"Path not found: {path}")
        if path.is_dir():
            files.extend(
                file_path for file_path in _walk_files(path, include_hidden=True, max_files=1000)
                if file_path.suffix == ".py"
            )
        elif path.suffix == ".py":
            files.append(path)
        else:
            raise ValueError(f"Not a Python file: {path}")
    files = files[:1000]
    errors = []
    for file_path in files:
        try:
            source = file_path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError) as error:
            errors.append(f"{file_path}: could not read ({error})")
            continue
        try:
            compile(source, str(file_path), "exec")
        except SyntaxError as error:
            errors.append(f"{file_path}:{error.lineno}:{error.offset}: {error.msg}")
        except ValueError as error:
            errors.append(f"{file_path}: {error}")
    if not files:
        return "No Python files found."
    if errors:
        return f"{len(errors)} problem(s) in {len(files)} Python file(s):\n" + "\n".join(errors)
    return f"All {len(files)} Python file(s) compile successfully."


def _tool_run_tests(args, ctx):
    root = _path_arg(args)
    if not root.exists() or not root.is_dir():
        raise ValueError(f"Project directory not found: {root}")
    command = _arg_text(args, "command").strip() or _detect_test_command(root)
    if not command:
        raise ValueError(
            "Could not detect a test command. Pass one explicitly, for example "
            '"python -m unittest" or "npm test".'
        )
    timeout = _arg_int(args, "timeout", 600, 1, MAX_COMMAND_TIMEOUT)
    if not _confirm_command(command, root, ctx.confirm_command):
        return "Command not run: the user denied permission."
    return _run_shell(command, root, timeout, ctx.cancel_event)


def _tool_undo_change(args, ctx):
    with _BACKUP_LOCK:
        if not _EDIT_BACKUPS:
            return "Nothing to undo."
        backup = _EDIT_BACKUPS.pop()
    path = Path(backup["path"])
    data = backup["data"]
    try:
        if data is None:
            if path.exists():
                path.unlink()
            return f"Undid creation of {path}."
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    except OSError as error:
        raise ValueError(f"Could not undo the last change to {path}: {error}") from error
    return f"Restored the previous contents of {path}."


# ---------------------------------------------------------------------------
# Tool schemas
# ---------------------------------------------------------------------------

def _string(description):
    return {"type": "string", "description": description}


def _integer(description, minimum=None, maximum=None):
    schema = {"type": "integer", "description": description}
    if minimum is not None:
        schema["minimum"] = minimum
    if maximum is not None:
        schema["maximum"] = maximum
    return schema


def _boolean(description):
    return {"type": "boolean", "description": description}


def _array(description, items=None):
    return {"type": "array", "description": description, "items": items or {"type": "string"}}


def _schema(name, description, properties=None, required=None):
    parameters = {"type": "object", "properties": properties or {}}
    if required:
        parameters["required"] = list(required)
    return {"type": "function", "function": {
        "name": name, "description": description, "parameters": parameters,
    }}


TOOLS = [
    # Files
    _schema("list_directory", "List files and folders at a path.",
            {"path": _string("Directory to list."),
             "show_hidden": _boolean("Include dotfiles. Defaults to true."),
             "long": _boolean("Show sizes and modification times."),
             "max_entries": _integer("Maximum entries to return (default 500).", 1, 10000)}),
    _schema("tree", "Show a bounded directory tree.",
            {"path": _string("Root directory."),
             "depth": _integer("Maximum recursion depth (default 2).", 1, 8),
             "include_hidden": _boolean("Include dotfiles and hidden directories."),
             "max_entries": _integer("Maximum entries to show (default 500).", 1, 5000)}),
    _schema("read_file", "Read a UTF-8 text file, optionally limited to a line range.",
            {"path": _string("File to read."),
             "start_line": _integer("First line to show (1-based).", 1),
             "end_line": _integer("Last line to show, inclusive.", 1),
             "max_chars": _integer("Maximum characters to return (default 100000).", 1, 500000)},
            ["path"]),
    _schema("read_files", "Read several text files in one call.",
            {"paths": _array("Files to read.", {"type": "string"}),
             "max_chars_per_file": _integer("Per-file character limit (default 40000).", 1, 200000)},
            ["paths"]),
    _schema("write_file", "Create, replace, or append to a UTF-8 text file.",
            {"path": _string("File to write."),
             "content": _string("Text to write."),
             "append": _boolean("Append instead of replacing the file."),
             "create_parents": _boolean("Create missing parent directories (default true).")},
            ["path", "content"]),
    _schema("edit_file", "Replace an exact snippet in a text file. Requires one match unless replace_all is true.",
            {"path": _string("File to edit."),
             "old_text": _string("Exact text or regular expression to find."),
             "new_text": _string("Replacement text."),
             "replace_all": _boolean("Replace every match."),
             "regex": _boolean("Treat old_text as a regular expression.")},
            ["path", "old_text", "new_text"]),
    _schema("search_files", "Search text files recursively, using ripgrep when available.",
            {"query": _string("Text or pattern to search for."),
             "path": _string("Root directory to search."),
             "glob": _string("Only search files matching this glob, for example **/*.py."),
             "literal": _boolean("Treat the query as literal text (default true)."),
             "case_sensitive": _boolean("Match case exactly."),
             "include_hidden": _boolean("Include hidden files and directories."),
             "max_results": _integer("Maximum matching lines (default 100).", 1, 1000)},
            ["query"]),
    _schema("find_files", "Find files recursively by glob pattern, for example **/*.py.",
            {"pattern": _string("Glob pattern (default *)."),
             "path": _string("Root directory."),
             "include_hidden": _boolean("Include hidden files."),
             "max_results": _integer("Maximum files to return (default 200).", 1, 5000)}),
    _schema("get_file_info", "Show metadata for a file or directory: size, timestamps, permissions, and line count.",
            {"path": _string("Path to inspect.")}, ["path"]),
    _schema("checksum_file", "Compute a cryptographic checksum for a file.",
            {"path": _string("File to hash."),
             "algorithm": _string("Hash algorithm such as sha256, sha1, md5, or blake2b.")},
            ["path"]),
    _schema("create_directory", "Create a directory, including missing parents.",
            {"path": _string("Directory to create."),
             "parents": _boolean("Create missing parent directories (default true).")},
            ["path"]),
    _schema("move_file", "Move or rename a file or directory.",
            {"source": _string("Path to move."),
             "destination": _string("New path, or an existing directory to move into."),
             "overwrite": _boolean("Replace an existing destination.")},
            ["source", "destination"]),
    _schema("copy_file", "Copy a file or directory.",
            {"source": _string("Path to copy."),
             "destination": _string("New path, or an existing directory to copy into."),
             "overwrite": _boolean("Replace an existing destination."),
             "recursive": _boolean("Allow copying directories.")},
            ["source", "destination"]),
    _schema("delete_file", "Delete a file. This always asks the user for approval.",
            {"path": _string("File to delete."),
             "missing_ok": _boolean("Do not fail when the file is already absent.")},
            ["path"]),
    _schema("delete_directory", "Delete a directory. This always asks the user for approval.",
            {"path": _string("Directory to delete."),
             "recursive": _boolean("Delete non-empty directories recursively.")},
            ["path"]),
    _schema("diff_files", "Show a unified diff between two text files.",
            {"path_a": _string("First file."),
             "path_b": _string("Second file."),
             "context": _integer("Context lines (default 3).", 0, 20)},
            ["path_a", "path_b"]),
    _schema("undo_change", "Restore the file affected by the most recent write, edit, or delete.",
            {}),

    # Git
    _schema("git_status", "Show the Git working tree status.",
            {"path": _string("Repository directory.")}),
    _schema("git_diff", "Show unstaged, staged, or ref-relative Git changes.",
            {"path": _string("Repository directory."),
             "staged": _boolean("Show staged changes."),
             "ref": _string("Compare against this commit or ref."),
             "files": _array("Only show these paths.", {"type": "string"}),
             "stat": _boolean("Show a diffstat instead of a full patch."),
             "name_only": _boolean("Show only changed file names.")}),
    _schema("git_log", "Show recent Git commits.",
            {"path": _string("Repository directory."),
             "limit": _integer("Number of commits (default 10).", 1, 100),
             "all": _boolean("Include all refs."),
             "grep": _string("Only commits whose message matches this text."),
             "files": _array("Only commits touching these paths.", {"type": "string"})}),
    _schema("git_show", "Inspect a commit or ref, including its patch.",
            {"path": _string("Repository directory."),
             "ref": _string("Commit or ref (default HEAD)."),
             "stat": _boolean("Include a diffstat (default true)."),
             "file": _string("Only show this path.")}),
    _schema("git_branch", "List, create, switch to, or delete Git branches.",
            {"path": _string("Repository directory."),
             "action": {"type": "string", "description": "list, current, create, switch, or delete.", "enum": ["list", "current", "create", "switch", "delete"]},
             "name": _string("Branch name."),
             "force": _boolean("Force deletion of an unmerged branch.")},
            ["action"]),
    _schema("git_stage", "Stage paths in a Git repository. Only call when the user asks to stage changes.",
            {"path": _string("Repository directory."),
             "paths": _array("Paths to stage.", {"type": "string"}),
             "all": _boolean("Stage every change.")}),
    _schema("git_unstage", "Unstage paths in a Git repository.",
            {"path": _string("Repository directory."),
             "paths": _array("Paths to unstage; omit to unstage everything.", {"type": "string"})}),
    _schema("git_commit", "Create a Git commit. Only call when the user asks to commit changes.",
            {"path": _string("Repository directory."),
             "message": _string("Commit message."),
             "amend": _boolean("Amend the previous commit."),
             "all": _boolean("Also commit tracked modified files.")},
            ["message"]),
    _schema("git_restore", "Restore paths from a ref or unstage them. Restoring the working tree asks for approval.",
            {"path": _string("Repository directory."),
             "paths": _array("Paths to restore.", {"type": "string"}),
             "ref": _string("Source ref (default HEAD)."),
             "staged": _boolean("Restore the index instead of the working tree.")},
            ["paths"]),
    _schema("git_stash", "List, create, apply, pop, show, or drop Git stashes.",
            {"path": _string("Repository directory."),
             "action": {"type": "string", "description": "list, show, push, pop, apply, or drop.", "enum": ["list", "show", "push", "pop", "apply", "drop"]},
             "message": _string("Stash message."),
             "include_untracked": _boolean("Include untracked files."),
             "ref": _string("Stash ref such as stash@{0}.")}),
    _schema("git_blame", "Show line-by-line commit attribution for a file.",
            {"path": _string("Repository directory."),
             "file": _string("File to blame."),
             "start_line": _integer("First line.", 1),
             "end_line": _integer("Last line.", 1),
             "ref": _string("Commit or ref to blame at.")},
            ["file"]),
    _schema("git_remote", "List configured Git remotes and URLs.",
            {"path": _string("Repository directory.")}),
    _schema("git_fetch", "Fetch changes from a Git remote. Asks for approval.",
            {"path": _string("Repository directory."),
             "remote": _string("Remote name (default all configured remotes when all=true)."),
             "all": _boolean("Fetch all remotes."),
             "prune": _boolean("Prune deleted remote branches.")}),
    _schema("git_pull", "Pull changes into the current branch. Asks for approval.",
            {"path": _string("Repository directory."),
             "remote": _string("Remote name."),
             "branch": _string("Branch name."),
             "rebase": _boolean("Rebase instead of merging.")}),
    _schema("git_push", "Push the current branch. Asks for approval and uses --force-with-lease for force pushes.",
            {"path": _string("Repository directory."),
             "remote": _string("Remote name."),
             "branch": _string("Branch name."),
             "set_upstream": _boolean("Set the upstream branch."),
             "force": _boolean("Force push with lease.")}),
    _schema("git_tag", "List, create, or delete Git tags.",
            {"path": _string("Repository directory."),
             "action": {"type": "string", "description": "list, create, or delete.", "enum": ["list", "create", "delete"]},
             "name": _string("Tag name."),
             "message": _string("Annotated tag message.")}),
    _schema("git_merge", "Merge a branch. Asks for approval.",
            {"path": _string("Repository directory."),
             "branch": _string("Branch to merge."),
             "message": _string("Merge commit message."),
             "no_ff": _boolean("Always create a merge commit.")},
            ["branch"]),

    # Shell and system
    _schema("run_command", "Run a shell command and return its output. Always asks the user for approval.",
            {"command": _string("Command to run."),
             "cwd": _string("Working directory."),
             "timeout": _integer("Timeout in seconds (default 600).", 1, MAX_COMMAND_TIMEOUT)},
            ["command"]),
    _schema("start_process", "Start a long-running command in the background and track its log.",
            {"command": _string("Command to start."),
             "cwd": _string("Working directory.")},
            ["command"]),
    _schema("process_status", "Show the status and recent log output of a background process.",
            {"id": _integer("Process id returned by start_process.", 1),
             "max_chars": _integer("Maximum log characters (default 4000).", 1, 50000)},
            ["id"]),
    _schema("process_list", "List background processes started by Ultron in this session.", {}),
    _schema("stop_process", "Stop a background process started by Ultron.",
            {"id": _integer("Process id returned by start_process.", 1)},
            ["id"]),
    _schema("system_info", "Show operating system, Python, CPU, memory, and disk information.",
            {"path": _string("Path whose disk should be inspected.")}),
    _schema("disk_usage", "Show total, used, and free disk space for a path.",
            {"path": _string("Path to inspect.")}),
    _schema("environment_info", "Read an environment variable, or list variable names without values.",
            {"name": _string("Variable name. Omit to list names."),
             "reveal": _boolean("Show values that look secret.")}),
    _schema("which_command", "Locate an executable on PATH, optionally printing its version.",
            {"command": _string("Executable name."),
             "version": _boolean("Run --version when available.")},
            ["command"]),

    # Web
    _schema("web_search", "Search the web for current information or sources.",
            {"query": _string("Search query."),
             "max_results": _integer("Number of results (default 5).", 1, 10)},
            ["query"]),
    _schema("fetch_webpage", "Read and extract text from a specific HTTP or HTTPS webpage.",
            {"url": _string("Webpage URL."),
             "max_chars": _integer("Maximum characters to return (default 12000).", 500, 100000)},
            ["url"]),
    _schema("http_request", "Send an HTTP request and show the status and response body. Non-GET requests ask for approval.",
            {"url": _string("Request URL."),
             "method": _string("HTTP method (default GET)."),
             "headers": {"type": "object", "description": "Header names and values.", "additionalProperties": {"type": "string"}},
             "body": _string("Raw request body."),
             "json_body": {"type": "object", "description": "JSON object to send as the body."},
             "timeout": _integer("Timeout in seconds (default 20).", 1, 120),
             "max_chars": _integer("Maximum response characters (default 20000).", 500, 200000)},
            ["url"]),
    _schema("download_file", "Download a URL to a local file.",
            {"url": _string("File URL."),
             "path": _string("Destination path."),
             "overwrite": _boolean("Replace an existing destination."),
             "max_bytes": _integer("Maximum download size (default 50 MB).", 1, 500000000)},
            ["url", "path"]),

    # Project inspection
    _schema("project_overview", "Summarize a project's size, file types, manifests, scripts, and suggested test command.",
            {"path": _string("Project directory.")}),
    _schema("find_todos", "Find TODO, FIXME, HACK, XXX, and BUG comments.",
            {"path": _string("Root directory."),
             "tags": _array("Custom tags to search for.", {"type": "string"}),
             "max_results": _integer("Maximum matches (default 100).", 1, 1000)}),
    _schema("code_stats", "Count files, lines, and bytes by file type.",
            {"path": _string("Root directory."),
             "max_files": _integer("Maximum files to scan (default 5000).", 1, 20000)}),
    _schema("python_check", "Check Python files for syntax errors without running them.",
            {"path": _string("File or directory to check."),
             "paths": _array("Several files or directories to check.", {"type": "string"})}),
    _schema("run_tests", "Run the project's test suite, detecting the command when possible.",
            {"path": _string("Project directory."),
             "command": _string("Explicit test command."),
             "timeout": _integer("Timeout in seconds (default 600).", 1, MAX_COMMAND_TIMEOUT)}),
]


TOOL_HANDLERS = {
    "list_directory": _tool_list_directory,
    "tree": _tool_tree,
    "read_file": _tool_read_file,
    "read_files": _tool_read_files,
    "write_file": _tool_write_file,
    "edit_file": _tool_edit_file,
    "search_files": _tool_search_files,
    "find_files": _tool_find_files,
    "get_file_info": _tool_get_file_info,
    "checksum_file": _tool_checksum_file,
    "create_directory": _tool_create_directory,
    "move_file": _tool_move_file,
    "copy_file": _tool_copy_file,
    "delete_file": _tool_delete_file,
    "delete_directory": _tool_delete_directory,
    "diff_files": _tool_diff_files,
    "undo_change": _tool_undo_change,
    "git_status": _tool_git_status,
    "git_diff": _tool_git_diff,
    "git_log": _tool_git_log,
    "git_show": _tool_git_show,
    "git_branch": _tool_git_branch,
    "git_stage": _tool_git_stage,
    "git_unstage": _tool_git_unstage,
    "git_commit": _tool_git_commit,
    "git_restore": _tool_git_restore,
    "git_stash": _tool_git_stash,
    "git_blame": _tool_git_blame,
    "git_remote": _tool_git_remote,
    "git_fetch": _tool_git_fetch,
    "git_pull": _tool_git_pull,
    "git_push": _tool_git_push,
    "git_tag": _tool_git_tag,
    "git_merge": _tool_git_merge,
    "run_command": _tool_run_command,
    "start_process": _tool_start_process,
    "process_status": _tool_process_status,
    "process_list": _tool_process_list,
    "stop_process": _tool_stop_process,
    "system_info": _tool_system_info,
    "disk_usage": _tool_disk_usage,
    "environment_info": _tool_environment_info,
    "which_command": _tool_which_command,
    "web_search": _tool_web_search,
    "fetch_webpage": _tool_fetch_webpage,
    "http_request": _tool_http_request,
    "download_file": _tool_download_file,
    "project_overview": _tool_project_overview,
    "find_todos": _tool_find_todos,
    "code_stats": _tool_code_stats,
    "python_check": _tool_python_check,
    "run_tests": _tool_run_tests,
}


TOOL_NAMES = [tool["function"]["name"] for tool in TOOLS]


def execute_tool(name, args, cancel_event=None, confirm_command=None):
    """Execute one tool and return a string result for the model."""
    handler = TOOL_HANDLERS.get(name)
    if handler is None:
        raise ValueError(f"Unknown tool: {name}")
    if not isinstance(args, dict):
        args = {}
    return handler(args, _ToolContext(cancel_event, confirm_command))


def _display_path(raw):
    try:
        return str(_resolve_path(raw if isinstance(raw, str) else "."))
    except (OSError, ValueError):
        return str(raw)


def tool_label(name, args):
    """Return a compact activity line without dumping file contents into the UI."""
    args = args if isinstance(args, dict) else {}
    path = _display_path(args.get("path", "."))
    labels = {
        "list_directory": f"Exploring {path}",
        "tree": f"Mapping {path}",
        "read_file": f"Reading {_display_path(args.get('path', ''))}",
        "read_files": f"Reading {len(args.get('paths') or [])} files",
        "write_file": f"Writing {_display_path(args.get('path', ''))}",
        "edit_file": f"Editing {_display_path(args.get('path', ''))}",
        "search_files": f"Searching {path} for {args.get('query', '')!r}",
        "find_files": f"Finding {args.get('pattern', '*')} in {path}",
        "get_file_info": f"Inspecting {_display_path(args.get('path', ''))}",
        "checksum_file": f"Hashing {_display_path(args.get('path', ''))}",
        "create_directory": f"Creating {_display_path(args.get('path', ''))}",
        "move_file": f"Moving {_display_path(args.get('source', ''))}",
        "copy_file": f"Copying {_display_path(args.get('source', ''))}",
        "delete_file": f"Deleting {_display_path(args.get('path', ''))}",
        "delete_directory": f"Deleting directory {_display_path(args.get('path', ''))}",
        "diff_files": f"Comparing {_display_path(args.get('path_a', ''))} and {_display_path(args.get('path_b', ''))}",
        "undo_change": "Undoing the last file change",
        "web_search": f"Searching the web for {args.get('query', '')!r}",
        "fetch_webpage": f"Reading webpage {args.get('url', '')}",
        "http_request": f"{str(args.get('method', 'GET')).upper()} {args.get('url', '')}",
        "download_file": f"Downloading {args.get('url', '')}",
        "run_command": f"Running: {_short_command(args.get('command', ''))}",
        "start_process": f"Starting: {_short_command(args.get('command', ''))}",
        "process_status": f"Checking process {args.get('id', '')}",
        "process_list": "Listing background processes",
        "stop_process": f"Stopping process {args.get('id', '')}",
        "system_info": "Checking system information",
        "disk_usage": f"Checking disk usage for {path}",
        "environment_info": f"Checking environment {args.get('name', '')}".strip(),
        "which_command": f"Locating {args.get('command', '')}",
        "project_overview": f"Reviewing project {path}",
        "find_todos": f"Finding TODOs in {path}",
        "code_stats": f"Counting code in {path}",
        "python_check": f"Checking Python syntax in {path}",
        "run_tests": f"Running tests in {path}",
    }
    if name in labels:
        return labels[name]
    if name.startswith("git_"):
        return f"Using {name.replace('_', ' ')} in {path}"
    return f"Using {name}"


def _short_command(command):
    compact = " ".join(str(command or "").split())
    return compact[:100] + ("..." if len(compact) > 100 else "")


def tools_summary(verbose=False):
    if verbose:
        return "\n".join(
            f"{tool['function']['name']}: {tool['function']['description']}" for tool in TOOLS
        )
    return " · ".join(TOOL_NAMES)
