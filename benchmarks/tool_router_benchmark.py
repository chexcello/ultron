"""Benchmark the shared light tool router.

Run without Ollama for the deterministic gate/validation measurement:
    python benchmarks/tool_router_benchmark.py

Run with a local Ollama and installed models for live latency/accuracy:
    python benchmarks/tool_router_benchmark.py --live --repeat 2

Live runs never mutate workspace data: tool plans execute against a stub
executor that records the selected tool names and returns a fixed success.
"""

import argparse
import json
import os
import statistics
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ultron import terminal_agent
from ultron.blueprints import chat as chat_blueprint
from ultron.constants import DEFAULT_SETTINGS, TOOL_ROUTER_MODEL_ID
from ultron.services import ollama, tool_router


ORDINARY_PROMPTS = (
    "Hello there",
    "Explain recursion in one paragraph.",
    "What is 2 + 2?",
    "Write a short poem about rain.",
    "Who was Ada Lovelace?",
)
WEB_TASKS = (
    ("What is on my calendar tomorrow?", {"read_calendar_events", "create_calendar_event"}),
    ("Create a note called Shopping with content buy milk", {"create_note"}),
    ("List my tasks that are due this week", {"read_tasks"}),
    ("Search my library for the router design notes", {"search_library", "read_document"}),
    ("Update the system prompt setting to be more concise", {"update_settings"}),
)
AGENT_TASKS = (
    ("Read sample.py and summarize what it does", {"read_file"}),
    ("Check the Git status of this directory", {"git_status"}),
    ("Run the test suite and show the result", {"run_tests", "python_check"}),
    ("Fix the bug in parser.py", {"read_file", "edit_file", "write_file", "git_diff"}),
    ("Search the project for TODO comments", {"find_todos", "search_files"}),
)


def _gate_benchmark(repeat):
    started = time.perf_counter()
    routed = 0
    checks = 0
    for _ in range(repeat):
        for text in ORDINARY_PROMPTS:
            checks += 1
            routed += int(tool_router.needs_routing(text, environment="web"))
            routed += int(tool_router.needs_routing(text, environment="agent"))
    elapsed_ms = (time.perf_counter() - started) * 1000
    return {
        "ordinary_checks": checks * 2,
        "ordinary_routed": routed,
        "gate_total_ms": round(elapsed_ms, 3),
        "gate_avg_ms": round(elapsed_ms / max(1, checks * 2), 4),
    }


def _stream_metrics(base_url, model, prompt):
    started = time.perf_counter()
    first = None
    for _token in ollama.stream_chat(
        base_url=base_url, model=model,
        messages=[{"role": "user", "content": prompt}],
        include_thinking=False, think=False,
    ):
        first = (time.perf_counter() - started) * 1000
        break
    total = (time.perf_counter() - started) * 1000
    return first, total


def _live_ttft(base_url, model, repeat):
    ttft, total = [], []
    for _ in range(repeat):
        for prompt in ORDINARY_PROMPTS:
            started = time.perf_counter()
            if tool_router.needs_routing(prompt, environment="web"):
                raise AssertionError("ordinary prompt unexpectedly needed routing")
            gate_ms = (time.perf_counter() - started) * 1000
            first, finish = _stream_metrics(base_url, model, prompt)
            # The gate runs before the model, so add its measured cost to TTFT.
            ttft.append(gate_ms + first)
            total.append(gate_ms + finish)
    return {
        "ordinary_ttft_ms_median": round(statistics.median(ttft), 2) if ttft else None,
        "ordinary_ttft_ms_max": round(max(ttft), 2) if ttft else None,
        "ordinary_response_ms_median": round(statistics.median(total), 2) if total else None,
        "ordinary_router_invocations": 0,
    }


def _live_routes(base_url, registry, tasks, repeat):
    latencies = []
    invoked = 0
    correct = 0
    executed = 0
    successful = 0
    for _ in range(repeat):
        for prompt, expected in tasks:
            started = time.perf_counter()
            plan = tool_router.route(base_url, prompt, registry, use_cache=False)
            latencies.append((time.perf_counter() - started) * 1000)
            invoked += 1
            selected = {call["name"] for call in plan.calls}
            if plan.status == "plan" and selected and selected <= expected:
                correct += 1
            if plan.status == "plan":
                results = tool_router.execute_plan(
                    registry, plan, lambda name, args: {"ok": True, "tool": name}
                )
                for result in results:
                    executed += 1
                    successful += int(result["success"])
    ordered = sorted(latencies)
    return {
        "tasks": len(tasks) * repeat,
        "router_invocations": invoked,
        "router_latency_ms_median": round(statistics.median(latencies), 2) if latencies else None,
        "router_latency_ms_p90": round(ordered[int(len(ordered) * 0.9) - 1], 2) if ordered else None,
        "router_latency_ms_max": round(max(latencies), 2) if latencies else None,
        "tool_selection_accuracy": round(correct / max(1, invoked), 3),
        "executions": executed,
        "successful_execution_rate": round(successful / max(1, executed), 3),
    }


def _cache_benchmark(base_url, registry):
    prompt = f"Create a note called CacheCheck{os.getpid()} with content cache test"
    before = tool_router.metrics().get("invocations", 0)
    started = time.perf_counter()
    first = tool_router.route(base_url, prompt, registry)
    first_ms = (time.perf_counter() - started) * 1000
    started = time.perf_counter()
    second = tool_router.route(base_url, prompt, registry)
    second_ms = (time.perf_counter() - started) * 1000
    after = tool_router.metrics().get("invocations", 0)
    return {
        "first_ms": round(first_ms, 2),
        "cached_route_ms": round(second_ms, 2),
        "first_status": first.status,
        "cached": second.cached,
        "router_invocations": after - before,
        "speedup": round(first_ms / max(second_ms, 0.001), 1),
    }


def _concurrency_benchmark(base_url, registry, threads=4):
    prompt = f"Read the note CacheConcurrency{os.getpid()}"
    before = tool_router.metrics().get("invocations", 0)
    barrier = threading.Barrier(threads)

    def one():
        barrier.wait()
        started = time.perf_counter()
        plan = tool_router.route(base_url, prompt, registry)
        return plan, (time.perf_counter() - started) * 1000

    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=threads) as pool:
        results = list(pool.map(lambda _index: one(), range(threads)))
    wall = (time.perf_counter() - started) * 1000
    after = tool_router.metrics().get("invocations", 0)
    return {
        "concurrent_requests": threads,
        "router_invocations": after - before,
        "wall_ms": round(wall, 2),
        "request_ms_max": round(max(ms for _plan, ms in results), 2),
        "all_cached_or_shared": all(plan.cached for plan, _ms in results[1:]),
        "statuses": sorted({plan.status for plan, _ms in results}),
    }


def _route_breakdown(metrics):
    keys = (
        "router_latency_ms_avg", "router_latency_ms_p50", "router_latency_ms_max",
        "router_model_loads", "router_load_ms_avg", "router_load_ms_max",
        "router_prompt_eval_ms_avg", "router_prompt_eval_ms_max",
        "router_prompt_tokens_avg", "router_eval_ms_avg", "router_eval_ms_max",
        "router_eval_tokens_avg", "cache_hits", "coalesced_requests",
        "ordinary_skips", "invalid_json", "fallbacks",
    )
    return {key: metrics.get(key) for key in keys if key in metrics}


def _memory_snapshot(base_url):
    report = {"loaded_models": [], "ollama_rss_mb": None, "mem_available_mb": None}
    try:
        models = ollama.running_models(base_url)
        report["loaded_models"] = [
            {
                "name": model.get("name") or model.get("model"),
                "size_mb": round(float(model.get("size") or 0) / 1_048_576, 1),
                "vram_mb": round(float(model.get("size_vram") or 0) / 1_048_576, 1),
            }
            for model in models
        ]
    except Exception:
        pass
    try:
        pid = subprocess.run(
            ["pgrep", "-x", "ollama"], capture_output=True, text=True, timeout=2
        ).stdout.strip().splitlines()
        if pid:
            with open(f"/proc/{pid[0]}/status", encoding="utf-8") as handle:
                for line in handle:
                    if line.startswith("VmRSS:"):
                        report["ollama_rss_mb"] = round(int(line.split()[1]) / 1024, 1)
                        break
    except Exception:
        pass
    try:
        with open("/proc/meminfo", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("MemAvailable:"):
                    report["mem_available_mb"] = round(int(line.split()[1]) / 1024, 1)
                    break
    except Exception:
        pass
    return report


def _cold_load_benchmark(base_url, registry):
    prompt = "Create a note called ColdLoad with content cold test"
    try:
        ollama.unload_model(base_url, TOOL_ROUTER_MODEL_ID)
    except Exception:
        return {"unloaded": False}
    time.sleep(0.5)
    before_loads = tool_router.metrics().get("router_model_loads", 0)
    started = time.perf_counter()
    plan = tool_router.route(base_url, prompt, registry, use_cache=False)
    wall = (time.perf_counter() - started) * 1000
    after = tool_router.metrics()
    return {
        "unloaded": True,
        "cold_route_ms": round(wall, 2),
        "status": plan.status,
        "model_loads": after.get("router_model_loads", 0) - before_loads,
        "load_ms": after.get("router_load_ms_max"),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--base-url", default="http://localhost:11434")
    parser.add_argument("--web-model", default="qwen3.5:2b")
    parser.add_argument("--repeat", type=int, default=1)
    args = parser.parse_args()

    repeated = max(1, args.repeat)
    report = {
        "router_model": TOOL_ROUTER_MODEL_ID,
        "gate": _gate_benchmark(repeated),
        "live": False,
    }
    if args.live:
        status = ollama.status(args.base_url)
        report["live"] = True
        report["ollama_available"] = bool(status.get("available"))
        if status.get("available"):
            report["router_installed"] = tool_router.available(
                args.base_url, use_cache=False
            )
            report["loaded_models"] = ollama.running_models(args.base_url)
            if report["router_installed"]:
                web_registry = chat_blueprint._web_tool_registry(dict(DEFAULT_SETTINGS))
                agent_registry = terminal_agent._agent_registry()
                report.update(_live_ttft(args.base_url, args.web_model, repeated))
                before_metrics = tool_router.metrics()
                report["web"] = _live_routes(args.base_url, web_registry, WEB_TASKS, repeated)
                report["agent"] = _live_routes(args.base_url, agent_registry, AGENT_TASKS, repeated)
                report["cache"] = _cache_benchmark(args.base_url, web_registry)
                report["concurrency"] = _concurrency_benchmark(args.base_url, web_registry)
                metrics = tool_router.metrics()
                report["metrics"] = metrics
                report["breakdown"] = _route_breakdown(metrics)
                if before_metrics.get("invocations") is not None:
                    report["breakdown"]["web_agent_invocations"] = (
                        metrics.get("invocations", 0) - before_metrics.get("invocations", 0)
                    )
                report["memory"] = _memory_snapshot(args.base_url)
                report["cold_load"] = _cold_load_benchmark(args.base_url, web_registry)
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
