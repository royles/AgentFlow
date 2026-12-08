#!/usr/bin/env python3
"""Measure how many flow runs AgentFlow handles at once, against a fake model with a set latency.

Each setting runs in its own process, because the number of run workers is read once at import.
Nothing leaves the machine: the model is a local fake, and the app runs with sign-in off in a temporary data folder.

    python3 scripts/benchmark.py --workers 4 16 64 --runs 200 --latency 2

The flow is a fan-out and join: two agents in parallel, each calling a tool, then a writer. With the judge on,
every agent step and every run is also judged, as in a real deployment.
"""

import argparse
import asyncio
import json
import os
import resource
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SPEC = {
    "goal": "Answer the request accurately.",
    "nodes": [
        {"id": "input", "type": "input"},
        {"id": "maths", "type": "agent", "data": {"name": "Maths", "role": "Works out numbers", "instructions": "Work out 12 * 7.", "tools": ["calculator"]}},
        {"id": "notes", "type": "agent", "data": {"name": "Notes", "role": "Records findings", "instructions": "Note what matters.", "tools": ["notes_write"]}},
        {"id": "writer", "type": "agent", "data": {"name": "Writer", "role": "Writes the answer", "instructions": "Write the answer."}},
        {"id": "output", "type": "output"},
    ],
    "edges": [
        {"source": "input", "target": "maths"}, {"source": "input", "target": "notes"},
        {"source": "maths", "target": "writer"}, {"source": "notes", "target": "writer"}, {"source": "writer", "target": "output"},
    ],
}


def _peak_rss_mb() -> float:
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith("VmHWM:"):
            return int(line.split()[1]) / 1024
    return 0.0


def _percentile(values: list[float], share: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(share * len(ordered)))]


def child(args) -> dict:
    """One measurement, in this process."""
    os.environ.update({
        "AGENTFLOW_DATA_DIR": tempfile.mkdtemp(prefix="agentflow-bench-"), "AGENTFLOW_AUTH": "off", "AGENTFLOW_SCHEDULER": "off",
        "AGENTFLOW_NOTIFY_LISTENERS": "off", "AGENTFLOW_RUN_WORKERS": str(args.workers), "AGENTFLOW_MAX_QUEUED_RUNS": "0",
        "AGENTFLOW_MAX_ACTIVE_RUNS_PER_USER": "0",
    })
    if args.model_concurrency is not None:
        os.environ["AGENTFLOW_MODEL_CONCURRENCY"] = str(args.model_concurrency)
    sys.path.insert(0, str(ROOT))
    import logging

    logging.disable(logging.WARNING)
    import httpx

    from tests import fake_openai
    from tests.helpers import Server

    in_flight = {"now": 0, "peak": 0, "calls": 0}
    lock = threading.Lock()

    async def slow_model(scope, receive, send):
        if scope["type"] != "http":
            return await fake_openai.app(scope, receive, send)
        with lock:
            in_flight["now"] += 1
            in_flight["calls"] += 1
            in_flight["peak"] = max(in_flight["peak"], in_flight["now"])
        try:
            if args.rate_limit and in_flight["now"] > args.rate_limit:
                await send({"type": "http.response.start", "status": 429, "headers": [(b"content-type", b"application/json"), (b"retry-after", b"1")]})
                await send({"type": "http.response.body", "body": json.dumps({"error": {"message": "Rate limited", "type": "rate_limit"}}).encode()})
                return
            await asyncio.sleep(args.latency)
            await fake_openai.app(scope, receive, send)
        finally:
            with lock:
                in_flight["now"] -= 1

    model = Server(slow_model).start()
    from backend import db
    from backend.main import app

    server = Server(app).start()
    client = httpx.Client(base_url=server.url, timeout=120)
    judge = {"provider": "same"} if args.judge else {"provider": "none"}
    client.put("/api/models", json={"openai": {"base_url": model.url + "/v1", "api_key": "sk-bench"}, "llm": {"provider": "openai", "model": "fake"}, "judge": judge}).raise_for_status()
    flow = client.post("/api/flows", json={"name": "Benchmark", "spec": SPEC}).json()

    peak_threads = 0
    stop = threading.Event()

    def sample():
        nonlocal peak_threads
        while not stop.wait(0.2):
            peak_threads = max(peak_threads, threading.active_count())

    threading.Thread(target=sample, daemon=True).start()
    began = time.monotonic()
    refused = 0
    ids = []
    for index in range(args.runs):
        reply = client.post(f"/api/flows/{flow['id']}/runs", json={"input": f"Request {index}: what is 12 * 7?"})
        if reply.status_code == 201:
            ids.append(reply.json()["id"])
        else:
            refused += 1
    submitted = time.monotonic() - began
    deadline = time.monotonic() + args.timeout
    while time.monotonic() < deadline:
        with db.connection() as conn:
            busy = conn.execute("SELECT COUNT(*) FROM runs WHERE status IN ('queued', 'running', 'waiting')").fetchone()[0]
        if not busy:
            break
        time.sleep(0.25)
    runs_done = time.monotonic() - began
    while args.judge and time.monotonic() < deadline:
        with db.connection() as conn:
            pending = conn.execute(
                "SELECT (SELECT COUNT(*) FROM runs WHERE json_valid(judgement) AND json_extract(judgement, '$.pending') = 1) + "
                "(SELECT COUNT(*) FROM steps WHERE json_valid(judgement) AND json_extract(judgement, '$.pending') = 1)").fetchone()[0]
        if not pending:
            break
        time.sleep(0.25)
    judged = time.monotonic() - began
    stop.set()
    used = resource.getrusage(resource.RUSAGE_SELF)
    with db.connection() as conn:
        rows = [dict(row) for row in conn.execute("SELECT status, error, created_at, started_at, finished_at FROM runs")]
    done = [row for row in rows if row["status"] == "done"]
    durations = [(row["finished_at"] - row["created_at"]) / 1000 for row in done]
    waits = [(row["started_at"] - row["created_at"]) / 1000 for row in done if row["started_at"]]
    errors = sorted({row["error"][:120] for row in rows if row["status"] != "done"})
    result = {
        "workers": args.workers, "runs": args.runs, "latency_s": args.latency, "model_concurrency": args.model_concurrency,
        "done": len(done), "failed": len(rows) - len(done), "refused": refused, "submit_s": round(submitted, 1),
        "all_runs_s": round(runs_done, 1), "all_judged_s": round(judged, 1) if args.judge else None,
        "runs_per_min": round(len(done) / runs_done * 60, 1) if runs_done else 0,
        "run_p50_s": round(_percentile(durations, 0.5), 1), "run_p95_s": round(_percentile(durations, 0.95), 1),
        "queue_wait_p50_s": round(_percentile(waits, 0.5), 1), "queue_wait_p95_s": round(_percentile(waits, 0.95), 1),
        "model_calls": in_flight["calls"], "peak_model_calls": in_flight["peak"], "peak_threads": peak_threads,
        "peak_rss_mb": round(_peak_rss_mb()), "cpu_s": round(used.ru_utime + used.ru_stime, 1),
        "cpu_cores_busy": round((used.ru_utime + used.ru_stime) / judged, 2) if judged else 0, "errors": errors[:3],
        "mean_run_s": round(statistics.mean(durations), 1) if durations else None,
    }
    os._exit(print(json.dumps(result), flush=True) or 0)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--workers", type=int, nargs="+", default=[4, 16, 64], help="AGENTFLOW_RUN_WORKERS values to try")
    parser.add_argument("--runs", type=int, default=100, help="runs started at once for each setting")
    parser.add_argument("--latency", type=float, default=1.0, help="seconds the fake model takes per call")
    parser.add_argument("--model-concurrency", type=int, default=None, help="AGENTFLOW_MODEL_CONCURRENCY to set")
    parser.add_argument("--rate-limit", type=int, default=0, help="the fake model answers 429 above this many calls at once (0: never)")
    parser.add_argument("--no-judge", dest="judge", action="store_false", help="turn automatic judging off")
    parser.add_argument("--timeout", type=float, default=900, help="give up on a setting after this many seconds")
    parser.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.child:
        args.workers = args.workers[0]
        child(args)
        return
    for workers in args.workers:
        command = [sys.executable, __file__, "--child", "--workers", str(workers), "--runs", str(args.runs), "--latency", str(args.latency),
                   "--rate-limit", str(args.rate_limit), "--timeout", str(args.timeout)]
        if args.model_concurrency is not None:
            command += ["--model-concurrency", str(args.model_concurrency)]
        if not args.judge:
            command.append("--no-judge")
        output = subprocess.run(command, capture_output=True, text=True, cwd=ROOT)
        line = next((item for item in reversed(output.stdout.splitlines()) if item.startswith("{")), "")
        print(line or f"workers={workers}: no result\n{output.stderr[-2000:]}", flush=True)


if __name__ == "__main__":
    main()
