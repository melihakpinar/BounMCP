"""Ask every question to the same model with BounMCP, without it, and with web search instead.

    uv run python eval/run.py --condition with --model claude-sonnet-5-5
    uv run python eval/run.py --condition without --model claude-sonnet-5-5
    uv run python eval/run.py --condition web --model claude-sonnet-5-5

Each question is a fresh `claude -p` session with no settings, no memory, no built-in tools and the
same system prompt; the only difference is the tools: the bounmcp server, none, or WebSearch and WebFetch. Finished answers
are kept, so an interrupted run continues where it stopped.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).parent
ROOT = HERE.parent
SYSTEM = (
    "You answer course planning questions of Boğaziçi University students. Today is 2026-12-17 and the current "
    "term is 2026/2027 Fall (2026/2027-1). Lecture slot n runs (8+n):00-(8+n):50. Days are M T W Th F St. "
    "Give your best answer, but do not invent facts. End with exactly one line 'ANSWER: <answer>' in the requested "
    "format, or 'ANSWER: UNKNOWN' if you cannot know it."
)


def ask(item: dict, condition: str, model: str, workdir: str) -> dict:
    servers = {"bounmcp": {"command": "uv", "args": ["--directory", str(ROOT), "run", "--no-sync", "bounmcp"]}}
    config = json.dumps({"mcpServers": servers if condition == "with" else {}})
    cmd = [
        "claude", "-p", "--model", model, "--system-prompt", SYSTEM, "--tools", "WebSearch,WebFetch" if condition == "web" else "", "--strict-mcp-config",
        "--mcp-config", config, "--setting-sources", "", "--no-session-persistence",
        "--output-format", "stream-json", "--verbose",
    ]
    if condition == "with":
        cmd += ["--allowedTools", "mcp__bounmcp"]
    if condition == "web":
        cmd += ["--allowedTools", "WebSearch,WebFetch"]
    prompt = f"{item['question']}\n\nAnswer format: {item['format']}"
    start = time.monotonic()
    out = subprocess.run(cmd, input=prompt, capture_output=True, text=True, cwd=workdir, timeout=420)
    events = [json.loads(line) for line in out.stdout.splitlines() if line.startswith("{")]
    result = next((e for e in events if e["type"] == "result"), None)
    if result is None or result.get("is_error"):
        raise RuntimeError(f"question {item['id']}: {(result or {}).get('result') or out.stderr[-500:]}")
    calls = [
        {"name": b["name"].removeprefix("mcp__bounmcp__"), "input": b["input"]}
        for e in events if e["type"] == "assistant" for b in e["message"]["content"] if b["type"] == "tool_use"
    ]
    init = next(e for e in events if e["type"] == "system" and e.get("subtype") == "init")
    return {
        "id": item["id"], "condition": condition, "model": model, "text": result["result"], "tool_calls": calls,
        "tools_available": len(init["tools"]), "seconds": round(time.monotonic() - start, 1),
        "cost_usd": result.get("total_cost_usd"),
    }


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--condition", choices=["with", "without", "web"], required=True)
    p.add_argument("--model", required=True)
    p.add_argument("--ids", help="comma-separated question ids; default all")
    p.add_argument("--parallel", type=int, default=4)
    args = p.parse_args()
    items = json.loads((HERE / "questions.json").read_text("utf-8"))
    out = HERE / "results" / f"{args.model}_{args.condition}.jsonl"
    out.parent.mkdir(exist_ok=True)
    done = {json.loads(line)["id"] for line in out.read_text("utf-8").splitlines()} if out.exists() else set()
    wanted = {int(i) for i in args.ids.split(",")} if args.ids else {i["id"] for i in items}
    todo = [i for i in items if i["id"] in wanted - done]

    def safe(item: dict) -> dict | None:
        try:
            return ask(item, args.condition, args.model, workdir)
        except (RuntimeError, subprocess.TimeoutExpired) as e:
            print(f"[failed] {item['id']}: {e}", flush=True)
            return None

    with tempfile.TemporaryDirectory() as workdir, ThreadPoolExecutor(args.parallel) as pool, out.open("a", encoding="utf-8") as f:
        for r in pool.map(safe, todo):
            if r:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
                f.flush()
                print(r["id"], f"{r['seconds']}s", [c["name"] for c in r["tool_calls"]], r["text"].splitlines()[-1][:100], flush=True)


if __name__ == "__main__":
    main()
