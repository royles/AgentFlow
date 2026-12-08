"""Reading runs, their steps and judgements; conversations; feedback; quality figures.

Runs belong to the user who started them (for a schedule, its owner). A user
sees their own runs; admins see every run.
"""

import asyncio
import time

from starlette.concurrency import run_in_threadpool

from backend import approvals, db, executor, flows, questions, runslots, security
from backend.errors import BadRequest, NotFound

RATINGS = ("up", "down", "")


def _mine_sql(alias: str = "") -> tuple[str, tuple]:
    if security.is_admin():
        return "1 = 1", ()
    prefix = f"{alias}." if alias else ""
    return f"{prefix}username = ?", (security.current_user(),)


def _step(row) -> dict:
    item = dict(row)
    item["tool_calls"] = db.loads(item["tool_calls"], [])
    item["judgement"] = db.loads(item["judgement"], None)
    item["thoughts"] = db.loads(item.get("thoughts") or "{}", {})
    item.pop("run_id", None)
    return item


def _run(row, steps: list | None = None, full: bool = True, pending: list | None = None, asked: list | None = None) -> dict:
    item = dict(row)
    item["pending_approvals"] = pending or []
    item["pending_questions"] = asked or []
    item["judgement"] = db.loads(item["judgement"], None)
    spec = db.loads(item.pop("spec"), {})
    if full:
        item["spec"] = spec
    item["elapsed_ms"] = (item["finished_at"] - item["started_at"]) if item["finished_at"] and item["started_at"] else None
    if steps is not None:
        item["steps"] = [_step(step) for step in steps]
    return item


def get_run(run_id: str) -> dict:
    where, params = _mine_sql()
    with db.connection() as conn:
        row = conn.execute(f"SELECT * FROM runs WHERE id = ? AND {where}", (run_id, *params)).fetchone()
        if row is None:
            raise NotFound("No such run.")
        steps = conn.execute("SELECT * FROM steps WHERE run_id = ? ORDER BY started_at, rowid", (run_id,)).fetchall()
    waiting = row["status"] == "waiting"
    return _run(row, steps, pending=approvals.pending_by_run([run_id]).get(run_id) if waiting else None,
                asked=questions.pending_by_run([run_id]).get(run_id) if waiting else None)


def get_runs(ids: list[str]) -> list[dict]:
    """Several runs in one call, for pages that watch the runs they show. Unknown ids are left out."""
    ids = list(dict.fromkeys(item for item in ids if item))[:50]
    if not ids:
        return []
    where, params = _mine_sql()
    marks = ", ".join("?" * len(ids))
    with db.connection() as conn:
        rows = conn.execute(f"SELECT * FROM runs WHERE id IN ({marks}) AND {where}", (*ids, *params)).fetchall()
        steps = conn.execute(f"SELECT * FROM steps WHERE run_id IN ({marks}) ORDER BY started_at, rowid", ids).fetchall()
    by_run: dict[str, list] = {}
    for step in steps:
        by_run.setdefault(step["run_id"], []).append(step)
    waiting_ids = [row["id"] for row in rows if row["status"] == "waiting"]
    waiting, asked = approvals.pending_by_run(waiting_ids), questions.pending_by_run(waiting_ids)
    found = {row["id"]: _run(row, by_run.get(row["id"], []), pending=waiting.get(row["id"]), asked=asked.get(row["id"])) for row in rows}
    return [found[item] for item in ids if item in found]


def list_runs(flow_id: str = "", status: str = "", source: str = "", verdict: str = "", limit: int = 50, offset: int = 0) -> dict:
    where, params = _mine_sql()
    clauses, values = [where], list(params)
    for column, value in (("flow_id", flow_id), ("status", status), ("source", source)):
        if value:
            clauses.append(f"{column} = ?")
            values.append(value)
    if verdict in ("pass", "warn", "fail"):
        clauses.append(f"{db.json_field('judgement', '$.verdict')} = ?")
        values.append(verdict)
    limit = max(1, min(int(limit), 200))
    with db.connection() as conn:
        total = conn.execute(f"SELECT COUNT(*) FROM runs WHERE {' AND '.join(clauses)}", values).fetchone()[0]
        rows = conn.execute(
            f"SELECT * FROM runs WHERE {' AND '.join(clauses)} ORDER BY created_at DESC LIMIT ? OFFSET ?", (*values, limit, max(0, int(offset)))
        ).fetchall()
        ids = [row["id"] for row in rows]
        marks = ",".join("?" * len(ids))
        stats = {}
        if ids:
            for item in conn.execute(
                f"SELECT run_id, COUNT(*) AS steps, AVG({db.json_field('judgement', '$.score')}) AS score, "
                f"SUM({db.json_field('judgement', '$.verdict')} = 'fail') AS fails, SUM({db.json_field('judgement', '$.verdict')} = 'warn') AS warns "
                f"FROM steps WHERE run_id IN ({marks}) GROUP BY run_id", ids
            ):
                stats[item["run_id"]] = dict(item)
    items = []
    waiting_ids = [row["id"] for row in rows if row["status"] == "waiting"]
    waiting, asked = approvals.pending_by_run(waiting_ids), questions.pending_by_run(waiting_ids)
    for row in rows:
        item = _run(row, full=False, pending=waiting.get(row["id"]), asked=asked.get(row["id"]))
        found = stats.get(row["id"], {})
        item["step_count"] = found.get("steps", 0)
        item["step_score"] = round(found["score"], 3) if found.get("score") is not None else None
        item["step_fails"], item["step_warns"] = found.get("fails") or 0, found.get("warns") or 0
        items.append(item)
    return {"runs": items, "total": total}


LIVE = ("queued", "running", "waiting")
LIVE_LIMIT = 100


def live() -> dict:
    """Runs still going, oldest first, with the steps in progress and what each waiting run waits for. Runs a sub-flow
    starts are shown as part of the run that started them."""
    where, params = _mine_sql()
    marks = ", ".join("?" * len(LIVE))
    with db.connection() as conn:
        counts = dict.fromkeys(LIVE, 0)
        for row in conn.execute(f"SELECT status, COUNT(*) FROM runs WHERE source != 'flow' AND status IN ({marks}) AND {where} GROUP BY status", (*LIVE, *params)):
            counts[row[0]] = row[1]
        rows = conn.execute(
            f"SELECT id, flow_id, flow_name, input, status, source, username, created_at, started_at, tokens_in, tokens_out "
            f"FROM runs WHERE source != 'flow' AND status IN ({marks}) AND {where} ORDER BY created_at LIMIT ?", (*LIVE, *params, LIVE_LIMIT)
        ).fetchall()
        ids = [row["id"] for row in rows]
        doing: dict[str, list] = {}
        if ids:
            id_marks = ", ".join("?" * len(ids))
            for step in conn.execute(
                f"SELECT run_id, name, kind, started_at FROM steps WHERE status = 'running' AND run_id IN ({id_marks}) ORDER BY started_at", ids
            ):
                doing.setdefault(step["run_id"], []).append({"name": step["name"], "kind": step["kind"], "started_at": step["started_at"]})
    waiting_ids = [row["id"] for row in rows if row["status"] == "waiting"]
    pending, asked = approvals.pending_by_run(waiting_ids), questions.pending_by_run(waiting_ids)
    position, items = 0, []
    for row in rows:
        item = dict(row)
        if row["status"] == "queued":
            position += 1
            item["position"] = position
        item["input"] = item["input"][:300]
        item["steps"] = doing.get(row["id"], [])
        item["approvals"] = len(pending.get(row["id"]) or [])
        item["questions"] = len(asked.get(row["id"]) or [])
        items.append(item)
    slots = runslots.stats()
    return {"runs": items, "counts": counts, "total": sum(counts.values()), "now": db.now_ms(),
            "slots": {"total": slots["slots"], "in_use": slots["working"], "waiting_for_slot": slots["waiting_for_slot"]}}


def start(flow_ref: str, payload: dict, source: str) -> dict:
    """Start a run. With wait, block until it finishes (up to `timeout` seconds) and return it. Request handlers use
    `start_and_wait` instead, which waits without holding a server thread."""
    flow = flows.get_flow(flow_ref)
    executor.check_channel(flow, source)
    text = str(payload.get("input") or "")
    conversation_id = str(payload.get("conversation_id") or "")
    if source == "ui" or conversation_id or payload.get("chat"):
        conversation_id = _conversation(flow, conversation_id, text)
    run = executor.create_run(flow, text, source, conversation_id)
    executor.submit(run["id"])
    if payload.get("wait"):
        deadline = time.monotonic() + _wait_seconds(payload)
        while time.monotonic() < deadline and _status(run["id"]) in ("queued", "running"):
            time.sleep(0.2)
        if payload.get("wait_for_judge"):
            while time.monotonic() < deadline and _judging(get_run(run["id"])):
                time.sleep(0.3)
    return get_run(run["id"])


def _wait_seconds(payload: dict) -> int:
    try:
        return max(1, min(int(payload.get("timeout") or 300), 900))
    except (TypeError, ValueError):
        return 300


async def start_and_wait(flow_ref: str, payload: dict, source: str) -> dict:
    """Start a run and, with wait, return when it finishes. The wait is on the event loop, not a server thread: the threads
    are shared by every request, so callers waiting on runs that take minutes would otherwise leave none for the pages."""
    run = await run_in_threadpool(start, flow_ref, {**payload, "wait": False}, source)
    if not payload.get("wait"):
        return run
    deadline = time.monotonic() + _wait_seconds(payload)
    while time.monotonic() < deadline and await run_in_threadpool(_status, run["id"]) in ("queued", "running"):
        await asyncio.sleep(0.25)
    if payload.get("wait_for_judge"):
        while time.monotonic() < deadline and _judging(await run_in_threadpool(get_run, run["id"])):
            await asyncio.sleep(0.3)
    return await run_in_threadpool(get_run, run["id"])


def _status(run_id: str) -> str:
    with db.connection() as conn:
        row = conn.execute("SELECT status FROM runs WHERE id = ?", (run_id,)).fetchone()
    return row["status"] if row else ""


def _judging(run: dict) -> bool:
    if run["status"] != "done":
        return False
    pending = [s for s in run["steps"] if isinstance(s["judgement"], dict) and s["judgement"].get("pending")]
    return bool(pending) or (isinstance(run["judgement"], dict) and bool(run["judgement"].get("pending")))


BUSY = ("queued", "running", "waiting")


def cancel(run_id: str, patience: float = 3.0) -> dict:
    """Stop a run. It stops at once if it is queued or waiting for an answer, and within a moment if a model or tool call is in flight."""
    run = get_run(run_id)
    if run["status"] not in BUSY:
        return {"id": run_id, "status": run["status"]}
    executor.cancel(run_id)
    with db.connection() as conn:
        conn.execute(
            "UPDATE runs SET status = 'cancelled', error = 'Stopped.', finished_at = ? WHERE id = ? AND status = 'queued'", (db.now_ms(), run_id)
        )
    approvals.wake()
    deadline = time.monotonic() + patience
    while time.monotonic() < deadline and _status(run_id) in BUSY:
        time.sleep(0.05)
    return {"id": run_id, "status": _status(run_id)}


def cancel_many(flow_ref: str = "", conversation_id: str = "") -> dict:
    """Stop every unfinished run of the caller's, optionally just for one flow or one chat."""
    clauses, params = ["status IN ('queued', 'running', 'waiting')"], []
    if flow_ref:
        clauses.append("flow_id = ?")
        params.append(flows.get_flow(flow_ref)["id"])
    if conversation_id:
        get_conversation(conversation_id)
        clauses.append("conversation_id = ?")
        params.append(conversation_id)
    with db.connection() as conn:
        ids = [row["id"] for row in conn.execute(f"SELECT id FROM runs WHERE {' AND '.join(clauses)} AND username = ?", (*params, security.current_user())).fetchall()]
    stopped = [cancel(run_id, patience=0)["id"] for run_id in ids]
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and any(_status(run_id) in BUSY for run_id in stopped):
        time.sleep(0.05)
    return {"stopped": stopped, "still_stopping": [run_id for run_id in stopped if _status(run_id) in BUSY]}


def rate(run_id: str, rating: str, comment: str = "") -> dict:
    get_run(run_id)
    rating = str(rating or "").strip().lower()
    if rating == "none":
        rating = ""
    if rating not in RATINGS:
        raise BadRequest("rating must be up, down or none.")
    with db.connection() as conn:
        conn.execute("UPDATE runs SET rating = ?, rating_comment = ? WHERE id = ?", (rating, str(comment or "").strip()[:1000], run_id))
    return get_run(run_id)


def rejudge(run_id: str) -> dict:
    from backend import judge

    run = get_run(run_id)
    if run["status"] != "done":
        raise BadRequest("Only finished runs can be judged.")
    judge.rejudge(run)
    return get_run(run_id)


# --- conversations -----------------------------------------------------------------------------

def _conversation(flow: dict, conversation_id: str, text: str) -> str:
    me = security.current_user()
    stamp = db.now_ms()
    with db.connection() as conn:
        if conversation_id:
            row = conn.execute("SELECT * FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
            if row is None or row["flow_id"] != flow["id"] or (row["username"] != me and not security.is_admin()):
                raise NotFound("No such conversation for this flow.")
            conn.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (stamp, conversation_id))
            return conversation_id
        conversation_id = db.new_id("chat")
        title = " ".join(text.split())[:80] or "New chat"
        conn.execute(
            "INSERT INTO conversations (id, flow_id, username, title, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
            (conversation_id, flow["id"], me, title, stamp, stamp),
        )
    return conversation_id


def list_conversations(flow_ref: str) -> list[dict]:
    flow = flows.get_flow(flow_ref)
    with db.connection() as conn:
        rows = conn.execute(
            "SELECT c.*, (SELECT COUNT(*) FROM runs r WHERE r.conversation_id = c.id) AS turns FROM conversations c "
            "WHERE c.flow_id = ? AND c.username = ? ORDER BY c.updated_at DESC LIMIT 100",
            (flow["id"], security.current_user()),
        ).fetchall()
    return [dict(row) for row in rows]


def get_conversation(conversation_id: str) -> dict:
    with db.connection() as conn:
        row = conn.execute("SELECT * FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
        if row is None or (row["username"] != security.current_user() and not security.is_admin()):
            raise NotFound("No such conversation.")
        runs = conn.execute("SELECT id FROM runs WHERE conversation_id = ? ORDER BY created_at", (conversation_id,)).fetchall()
    return {**dict(row), "runs": [get_run(item["id"]) for item in runs]}


def delete_conversation(conversation_id: str) -> None:
    get_conversation(conversation_id)
    cancel_many(conversation_id=conversation_id)
    with db.connection() as conn:
        conn.execute("DELETE FROM conversations WHERE id = ?", (conversation_id,))
        conn.execute("UPDATE runs SET conversation_id = '' WHERE conversation_id = ?", (conversation_id,))


# --- quality -----------------------------------------------------------------------------------

def quality(flow_id: str = "", days: int = 30) -> dict:
    """Judge and feedback figures for the caller's runs, overall and per agent."""
    where, params = _mine_sql("r")
    clauses, values = [where, "r.created_at >= ?"], [*params, db.now_ms() - max(1, min(int(days), 3650)) * 86_400_000]
    if flow_id:
        clauses.append("r.flow_id = ?")
        values.append(flow_id)
    condition = " AND ".join(clauses)
    with db.connection() as conn:
        totals = dict(conn.execute(
            f"SELECT COUNT(*) AS runs, SUM(r.status = 'done') AS done, SUM(r.status = 'failed') AS failed, "
            f"AVG({db.json_field('r.judgement', '$.score')}) AS run_score, "
            f"SUM({db.json_field('r.judgement', '$.verdict')} = 'pass') AS pass, SUM({db.json_field('r.judgement', '$.verdict')} = 'warn') AS warn, "
            f"SUM({db.json_field('r.judgement', '$.verdict')} = 'fail') AS fail, SUM(r.rating = 'up') AS up, SUM(r.rating = 'down') AS down, "
            f"AVG(r.finished_at - r.started_at) AS avg_ms, SUM(r.tokens_in) AS tokens_in, SUM(r.tokens_out) AS tokens_out "
            f"FROM runs r WHERE {condition}", values).fetchone())
        agents = [dict(row) for row in conn.execute(
            f"SELECT r.flow_id, r.flow_name, s.node_id, s.name, COUNT(*) AS steps, "
            f"AVG({db.json_field('s.judgement', '$.score')}) AS score, "
            f"AVG({db.json_field('s.judgement', '$.scores.goal_alignment')}) AS goal_alignment, "
            f"AVG({db.json_field('s.judgement', '$.scores.intent_fidelity')}) AS intent_fidelity, "
            f"AVG({db.json_field('s.judgement', '$.scores.role_adherence')}) AS role_adherence, "
            f"AVG({db.json_field('s.judgement', '$.scores.quality')}) AS quality, "
            f"SUM({db.json_field('s.judgement', '$.verdict')} = 'fail') AS fail, SUM({db.json_field('s.judgement', '$.verdict')} = 'warn') AS warn, "
            f"SUM(s.attempt > 1) AS retries "
            f"FROM steps s JOIN runs r ON r.id = s.run_id WHERE {condition} AND s.status = 'done' "
            f"GROUP BY r.flow_id, s.node_id ORDER BY score IS NULL, score", values)]
        concerns = [
            {"run_id": row["run_id"], "step_id": row["id"], "name": row["name"], "flow_name": row["flow_name"], "judgement": db.loads(row["judgement"], {})}
            for row in conn.execute(
                f"SELECT s.id, s.run_id, s.name, s.judgement, r.flow_name FROM steps s JOIN runs r ON r.id = s.run_id "
                f"WHERE {condition} AND {db.json_field('s.judgement', '$.verdict')} IN ('warn', 'fail') ORDER BY s.started_at DESC LIMIT 20", values)
        ]
    round3 = lambda value: round(value, 3) if isinstance(value, float) else value
    return {
        "totals": {key: round3(value) if value is not None else (0 if key not in ("run_score", "avg_ms") else None) for key, value in totals.items()},
        "agents": [{key: round3(value) for key, value in item.items()} for item in agents],
        "concerns": concerns,
    }


def purge(days: int) -> int:
    if days <= 0:
        return 0
    cutoff = db.now_ms() - days * 86_400_000
    with db.connection() as conn:
        return conn.execute("DELETE FROM runs WHERE created_at < ?", (cutoff,)).rowcount
