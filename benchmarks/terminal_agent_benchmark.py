"""Compare terminal-agent latency against an optional Git baseline revision.

Run from the repository root, for example:
    python benchmarks/terminal_agent_benchmark.py --baseline-ref HEAD --repeat 2

All file-edit scenarios use a temporary directory. Shell-command approvals are
denied, and the shared Ollama model is never unloaded.
"""

import argparse
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ultron import terminal_agent


MODEL = "openbmb/minicpm5-2b:latest"
TASKS = (
    (
        "file_inspection",
        "Read sample.py and summarize its purpose in one sentence.",
        {"sample.py": "def add(a, b):\n    return a + b\n"},
    ),
    (
        "git_status",
        "Check this repository’s Git status and summarize whether it has changes.",
        {"README.md": "Temporary benchmark repository.\n"},
    ),
    (
        "small_edit",
        'Read hello.py, change it to print "Hello, Ultron!", and do not run commands.',
        {"hello.py": 'print("hello")\n'},
    ),
    (
        "multi_file_edit",
        "Read math_utils.py and test_math_utils.py. Add a multiply function and one "
        "unit test for it. Do not run commands.",
        {
            "math_utils.py": "def add(a, b):\n    return a + b\n",
            "test_math_utils.py": (
                "import unittest\nfrom math_utils import add\n\n"
                "class MathTests(unittest.TestCase):\n"
                "    def test_add(self):\n"
                "        self.assertEqual(add(2, 3), 5)\n"
            ),
        },
    ),
    (
        "independent_reads",
        "Read alpha.py and beta.py independently, then summarize both.",
        {"alpha.py": "ALPHA = 1\n", "beta.py": "BETA = 2\n"},
    ),
    (
        "multi_round_bugfix",
        "Inspect parser.py and test_parser.py, fix the empty-list behavior so the test "
        "is correct and safe, then reread the changed files. Do not run commands.",
        {
            "parser.py": "def average(values):\n    return sum(values) / len(values)\n",
            "test_parser.py": (
                "from parser import average\n\n"
                "def test_average_empty():\n    assert average([]) == 0\n"
            ),
        },
    ),
)


def _load_baseline(ref):
    source = subprocess.run(
        ["git", "show", f"{ref}:ultron/terminal_agent.py"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    name = "ultron._terminal_agent_benchmark_baseline"
    spec = importlib.util.spec_from_loader(name, loader=None)
    module = importlib.util.module_from_spec(spec)
    module.__package__ = "ultron"
    module.__file__ = f"{ref}:ultron/terminal_agent.py"
    exec(compile(source, f"{ref}:ultron/terminal_agent.py", "exec"), module.__dict__)
    return module


def _run_agent(module, url, model, prompt, thinking, workspace):
    agent = module.TerminalAgent(url, model, max_rounds=8)
    agent.thinking = thinking
    agent.confirm_command = lambda _command, _cwd: False
    started = time.perf_counter()
    marks = {}
    rounds = []
    tools = []
    lock = threading.Lock()
    original_emit = agent.emit
    original_request = module._request
    original_tool = module._tool

    def emit(kind, text):
        now = (time.perf_counter() - started) * 1000
        if kind == "assistant":
            marks.setdefault("first_visible_answer_ms", now)
        elif kind == "tool":
            marks.setdefault("first_tool_execution_ms", now)
        original_emit(kind, text)

    agent.emit = emit

    def request(*args, **kwargs):
        round_started = time.perf_counter()
        round_metrics = {"started_ms": (round_started - started) * 1000}
        rounds.append(round_metrics)
        callback = args[3] if len(args) > 3 else kwargs.get("on_delta")

        def delta(kind, text):
            now = (time.perf_counter() - started) * 1000
            if kind == "reasoning":
                marks.setdefault("first_thinking_token_ms", now)
            elif kind == "assistant":
                marks.setdefault("first_answer_token_ms", now)
            if callback:
                callback(kind, text)

        if len(args) > 3:
            args = list(args)
            args[3] = delta
        else:
            kwargs["on_delta"] = delta
        response = original_request(*args, **kwargs)
        round_metrics["duration_ms"] = (
            time.perf_counter() - round_started
        ) * 1000
        calls = (response.get("message") or {}).get("tool_calls") or []
        round_metrics["tool_calls"] = len(calls)
        if calls:
            marks.setdefault(
                "first_tool_call_ms", (time.perf_counter() - started) * 1000
            )
        return response

    def tool(name, args, *tool_args, **tool_kwargs):
        tool_started = time.perf_counter()
        record = {"name": name, "started_ms": (tool_started - started) * 1000}
        try:
            return original_tool(name, args, *tool_args, **tool_kwargs)
        finally:
            record["duration_ms"] = (time.perf_counter() - tool_started) * 1000
            record["completed_ms"] = (time.perf_counter() - started) * 1000
            with lock:
                tools.append(record)

    failure = None
    old_cwd = Path.cwd()
    os.chdir(workspace)
    try:
        with (
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
            _patch(module, "_request", request),
            _patch(module, "_tool", tool),
        ):
            agent.prepare_request()
            agent.ask(prompt)
    except Exception as error:
        failure = f"{type(error).__name__}: {error}"
    finally:
        os.chdir(old_cwd)
    elapsed = (time.perf_counter() - started) * 1000
    return {
        "thinking": thinking,
        "total_ms": round(elapsed, 2),
        "first_visible_answer_ms": _rounded(marks.get("first_visible_answer_ms")),
        "first_model_answer_ms": _rounded(marks.get("first_answer_token_ms")),
        "first_thinking_ms": _rounded(marks.get("first_thinking_token_ms")),
        "first_tool_call_ms": _rounded(marks.get("first_tool_call_ms")),
        "first_tool_execution_ms": _rounded(marks.get("first_tool_execution_ms")),
        "model_rounds": len(rounds),
        "model_round_ms": [_rounded(item["duration_ms"]) for item in rounds],
        "tool_calls": sum(item["tool_calls"] for item in rounds),
        "tool_execution_ms": [_rounded(item["duration_ms"]) for item in tools],
        "tool_names": [item["name"] for item in tools],
        "internal_metrics": getattr(agent, "last_metrics", {}),
        "failure": failure,
    }


class _patch:
    def __init__(self, obj, name, value):
        self.obj, self.name, self.value = obj, name, value

    def __enter__(self):
        self.old = getattr(self.obj, self.name)
        setattr(self.obj, self.name, self.value)
        return self

    def __exit__(self, *_exc):
        setattr(self.obj, self.name, self.old)


def _rounded(value):
    return round(value, 2) if value is not None else None


def _warm_model(url, model):
    terminal_agent._request(
        url,
        model,
        [{"role": "user", "content": "Reply with OK."}],
        lambda _kind, _text: None,
        num_ctx=terminal_agent._num_ctx(),
        thinking=False,
        tools=[],
    )


def _seed_files(directory, files):
    for name, content in (files or {}).items():
        (directory / name).write_text(content, encoding="utf-8")


def _run_matrix(
    module, label, url, model, repeat, thinking_modes, selected_cases,
    repeat_offset=0,
):
    results = []
    selected_tasks = [
        task for task in TASKS
        if selected_cases is None or task[0] in selected_cases
    ]
    for repeat_index in range(repeat):
        for name, prompt, files in selected_tasks:
            with tempfile.TemporaryDirectory(prefix="ultron-agent-bench-") as path:
                workspace = Path(path)
                _seed_files(workspace, files)
                if name == "git_status":
                    subprocess.run(
                        ["git", "init", "--quiet", str(workspace)],
                        check=True,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                mode = False if False in thinking_modes else thinking_modes[0]
                result = _run_agent(module, url, model, prompt, mode, workspace)
                row = {
                    "implementation": label,
                    "repeat": repeat_offset + repeat_index + 1,
                    "case": name,
                    **result,
                }
                results.append(row)
                print(json.dumps(row, ensure_ascii=False))

        if selected_cases is None or "simple_chat_thinking_comparison" in selected_cases:
            prompt = "What is 2 + 2? Answer in one short sentence."
            with tempfile.TemporaryDirectory(prefix="ultron-agent-bench-") as path:
                for mode in (False, True):
                    if mode not in thinking_modes:
                        continue
                    result = _run_agent(module, url, model, prompt, mode, Path(path))
                    row = {
                        "implementation": label,
                        "repeat": repeat_offset + repeat_index + 1,
                        "case": "simple_chat_thinking_comparison",
                        **result,
                    }
                    results.append(row)
                    print(json.dumps(row, ensure_ascii=False))
    return results


def _summary(results):
    summary = {}
    for label in dict.fromkeys(row["implementation"] for row in results):
        rows = [row for row in results if row["implementation"] == label]
        tool_durations = [
            duration
            for row in rows
            for duration in row["tool_execution_ms"]
        ]
        model_round_durations = [
            duration
            for row in rows
            for duration in row["model_round_ms"]
        ]
        visible_times = [
            row["first_visible_answer_ms"] for row in rows
            if row["first_visible_answer_ms"] is not None
        ]
        summary[label] = {
            "median_first_visible_answer_ms": (
                _rounded(statistics.median(visible_times)) if visible_times else None
            ),
            "median_first_thinking_ms": _rounded(statistics.median(
                row["first_thinking_ms"] for row in rows
                if row["first_thinking_ms"] is not None
            )) if any(row["first_thinking_ms"] is not None for row in rows) else None,
            "median_first_tool_call_ms": _rounded(statistics.median(
                row["first_tool_call_ms"] for row in rows
                if row["first_tool_call_ms"] is not None
            )) if any(row["first_tool_call_ms"] is not None for row in rows) else None,
            "median_total_ms": _rounded(statistics.median(row["total_ms"] for row in rows)),
            "median_model_rounds": _rounded(statistics.median(row["model_rounds"] for row in rows)),
            "tool_call_count": sum(row["tool_calls"] for row in rows),
            "average_tool_execution_ms": (
                _rounded(statistics.mean(tool_durations)) if tool_durations else None
            ),
            "average_model_round_ms": (
                _rounded(statistics.mean(model_round_durations))
                if model_round_durations else None
            ),
        }
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default=MODEL)
    parser.add_argument("--url", default=None)
    parser.add_argument("--context", type=int, default=None)
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--baseline-ref", help="Git ref to compare with the working tree.")
    parser.add_argument("--thinking", choices=("off", "on", "both"), default="both")
    parser.add_argument(
        "--cases",
        nargs="+",
        choices=[task[0] for task in TASKS] + ["simple_chat_thinking_comparison"],
        help="Limit the run to selected cases; by default, run the full matrix.",
    )
    args = parser.parse_args(argv)
    if args.repeat < 1:
        parser.error("--repeat must be at least 1")
    settings = terminal_agent._settings()
    url = args.url or settings.get("ollama_url", "http://localhost:11434")
    modes = (
        (False, True) if args.thinking == "both"
        else (args.thinking == "on",)
    )
    if args.context:
        context = terminal_agent.normalize_num_ctx(args.context, default=None)
        if context is None:
            parser.error("Context must be a supported Ollama context size.")
        terminal_agent._set_num_ctx(context, persist=False)
    modules = []
    if args.baseline_ref:
        baseline = _load_baseline(args.baseline_ref)
        if args.context:
            baseline._set_num_ctx(context, persist=False)
        modules.append((args.baseline_ref, baseline))
    modules.append(("working_tree", terminal_agent))
    if len(modules) == 2 and modules[0][1] is terminal_agent:
        parser.error("Baseline and working tree must be distinct.")

    warmup_started = time.perf_counter()
    _warm_model(url, args.model)
    warmup_ms = _rounded((time.perf_counter() - warmup_started) * 1000)

    all_results = []
    for repeat_index in range(args.repeat):
        for label, module in modules:
            all_results.extend(
                _run_matrix(
                    module, label, url, args.model, 1, modes, args.cases,
                    repeat_offset=repeat_index,
                )
            )
    print(json.dumps({
        "summary": _summary(all_results),
        "model": args.model,
        "context": args.context or terminal_agent._num_ctx(),
        "temperature": terminal_agent._temperature(),
        "thinking_modes": ["on" if mode else "off" for mode in modes],
        "warmup_ms": warmup_ms,
        "cold_start": "not measured; all trials follow one unmeasured warm-up",
        "results": len(all_results),
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
