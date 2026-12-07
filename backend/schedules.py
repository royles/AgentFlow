"""Run flows on a schedule.

A schedule is a flow, a cron expression with a time zone, and the input to send.
It runs as the user who made it, so the run sees what they can see and is
recorded under their name. One scheduler thread wakes every 20 seconds, starts
whatever is due, and moves each schedule's next run time forward. A schedule
whose previous run is still going skips that turn rather than piling up runs.
"""

import logging
import threading
from datetime import datetime, timezone

from backend import cron, db, executor, flows, security
from backend.errors import BadRequest, Forbidden, NotFound
from backend.security import store

log = logging.getLogger("agentflow")
TICK_SECONDS = 20
_stop = threading.Event()
_thread: threading.Thread | None = None


def _iso(ms: int | None, tz: str) -> str:
    if not ms:
        return ""
    return datetime.fromtimestamp(ms / 1000, timezone.utc).astimezone(cron.zone(tz)).isoformat(timespec="minutes")


def _public(row) -> dict:
    item = dict(row)
    item["enabled"] = bool(item["enabled"])
    item["next_run"] = _iso(item["next_run_at"], item["timezone"]) if item["enabled"] else ""
    item["can_edit"] = security.owns(item["owner"])
    if item["last_run_id"]:
        with db.connection() as conn:
            run = conn.execute("SELECT status FROM runs WHERE id = ?", (item["last_run_id"],)).fetchone()
        if run is not None and item["last_status"] == "started":
            item["last_status"] = run["status"]
    try:
        item["flow_name"] = flows.get_flow(item["flow_id"])["name"]
    except NotFound:
        item["flow_name"] = ""
    return item


def _next_ms(expression: str, tz: str) -> int:
    return int(cron.next_times(expression, tz, 1)[0].timestamp() * 1000)


def preview(expression: str, tz: str = "UTC") -> dict:
    times = cron.next_times(expression, tz, 5)
    return {"cron": cron.Cron(expression).expression, "timezone": tz, "next": [moment.isoformat(timespec="minutes") for moment in times]}


def list_schedules(flow_id: str = "") -> list[dict]:
    where, params = security.owned_sql()
    clauses, values = [where], list(params)
    if flow_id:
        clauses.append("flow_id = ?")
        values.append(flow_id)
    with db.connection() as conn:
        rows = conn.execute(f"SELECT * FROM schedules WHERE {' AND '.join(clauses)} ORDER BY created_at DESC", values).fetchall()
    return [_public(row) for row in rows]


def _row(schedule_id: str):
    where, params = security.owned_sql()
    with db.connection() as conn:
        row = conn.execute(f"SELECT * FROM schedules WHERE id = ? AND {where}", (schedule_id, *params)).fetchone()
    if row is None:
        raise NotFound("No such schedule.")
    return row


def _clean(payload: dict, existing: dict | None) -> dict:
    merged = {**(existing or {}), **{k: v for k, v in payload.items() if v is not None}}
    flow = flows.get_flow(str(merged.get("flow_id") or ""))
    executor.check_channel(flow, "schedule")
    expression = cron.Cron(str(merged.get("cron") or "")).expression
    tz = str(merged.get("timezone") or "UTC").strip() or "UTC"
    cron.zone(tz)
    text = str(merged.get("input") or "").strip()
    if not text:
        raise BadRequest("Enter the input to send to the flow each time it runs.")
    name = " ".join(str(merged.get("name") or "").split())[:80] or f"{flow['name']} schedule"
    return {"flow_id": flow["id"], "cron": expression, "timezone": tz, "input": text[:20000], "name": name, "enabled": bool(merged.get("enabled", True))}


def create(payload: dict) -> dict:
    clean = _clean(payload, None)
    schedule_id = db.new_id("sch")
    with db.connection() as conn:
        conn.execute(
            "INSERT INTO schedules (id, flow_id, owner, name, cron, timezone, input, enabled, created_at, next_run_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (schedule_id, clean["flow_id"], security.new_owner(), clean["name"], clean["cron"], clean["timezone"], clean["input"],
             int(clean["enabled"]), db.now_ms(), _next_ms(clean["cron"], clean["timezone"])),
        )
    return _public(_row(schedule_id))


def update(schedule_id: str, payload: dict) -> dict:
    row = dict(_row(schedule_id))
    clean = _clean(payload, row)
    with db.connection() as conn:
        conn.execute(
            "UPDATE schedules SET flow_id = ?, name = ?, cron = ?, timezone = ?, input = ?, enabled = ?, next_run_at = ? WHERE id = ?",
            (clean["flow_id"], clean["name"], clean["cron"], clean["timezone"], clean["input"], int(clean["enabled"]),
             _next_ms(clean["cron"], clean["timezone"]), schedule_id),
        )
    return _public(_row(schedule_id))


def delete(schedule_id: str) -> None:
    _row(schedule_id)
    with db.connection() as conn:
        conn.execute("DELETE FROM schedules WHERE id = ?", (schedule_id,))


def run_now(schedule_id: str) -> dict:
    row = _row(schedule_id)
    if not security.owns(row["owner"]):
        raise Forbidden("Only the schedule's owner or an admin can run it.")
    return _fire(dict(row), manual=True)


def _fire(row: dict, manual: bool = False) -> dict:
    """Start the schedule's run as its owner."""
    user = store.get_user(row["owner"]) if security.enabled() else None
    if security.enabled() and (user is None or user["disabled"]):
        raise BadRequest(f"The schedule's owner {row['owner']!r} no longer exists or is disabled.")
    roles = frozenset(user["roles"].split(",")) if user else frozenset(store.ROLES)
    token = security.set_current(security.Principal(row["owner"] if user else "", roles, "api", "schedule"))
    try:
        flow = flows.get_flow(row["flow_id"])
        run = executor.create_run(flow, row["input"], "schedule", schedule_id=row["id"])
        executor.submit(run["id"])
    finally:
        security.reset_current(token)
    with db.connection() as conn:
        conn.execute("UPDATE schedules SET last_run_at = ?, last_run_id = ?, last_status = 'started' WHERE id = ?",
                     (db.now_ms(), run["id"], row["id"]))
    return {"run_id": run["id"], "manual": manual}


def tick() -> int:
    """Start every enabled schedule that is due. Returns how many runs were started."""
    started = 0
    stamp = db.now_ms()
    with db.connection() as conn:
        due = [dict(row) for row in conn.execute("SELECT * FROM schedules WHERE enabled = 1 AND next_run_at <= ?", (stamp,))]
    for row in due:
        try:
            following = _next_ms(row["cron"], row["timezone"])
        except BadRequest:
            following = None
        with db.connection() as conn:
            conn.execute("UPDATE schedules SET next_run_at = ? WHERE id = ?", (following, row["id"]))
            busy = row["last_run_id"] and conn.execute(
                "SELECT 1 FROM runs WHERE id = ? AND status IN ('queued', 'running')", (row["last_run_id"],)).fetchone()
        if busy:
            with db.connection() as conn:
                conn.execute("UPDATE schedules SET last_status = 'skipped: previous run still going' WHERE id = ?", (row["id"],))
            continue
        try:
            _fire(row)
            started += 1
        except Exception as exc:
            log.warning("Schedule %s could not start: %s", row["id"], exc)
            with db.connection() as conn:
                conn.execute("UPDATE schedules SET last_status = ? WHERE id = ?", (f"failed to start: {exc}"[:300], row["id"]))
    return started


def _loop() -> None:
    while not _stop.wait(TICK_SECONDS):
        try:
            tick()
        except Exception:
            log.exception("Scheduler tick failed")


def start() -> None:
    global _thread
    if _thread and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, name="scheduler", daemon=True)
    _thread.start()


def stop() -> None:
    _stop.set()
