"""Telling people about approval requests, and taking their replies.

Nothing here can fail or slow a run: approvals only calls `requested`,
`decided` and `expired`, which wake a background worker. The worker reads the
database, so a restart loses nothing, and it records every message it sends in
`notify_log` so none is sent twice.

For each request group waiting for a person it sends, once per chosen channel
(email, Slack, SMS or WhatsApp): the request, after the person's chosen delay; a
single reminder when half the waiting time is gone; and a note if it ran out.
Browser notifications are shown by the open page itself. Requests from the API
or MCP are not pushed unless the person asked for that, because the caller
receives them in the response.
"""

import logging
import threading
import time

from backend import db
from backend.errors import BadRequest
from backend.notify import channels, config, messages, prefs, replies

log = logging.getLogger("agentflow")
SERVER_CHANNELS = ("email", "slack", "sms")
RETRIES = 3
RETRY_AFTER_MS = 30_000
POLL_SECONDS = 15

_wake = threading.Event()
_stop = threading.Event()
_thread: threading.Thread | None = None
_slack_thread: threading.Thread | None = None


def requested(approvals: list[dict]) -> None:
    _wake.set()


def decided(approvals: list[dict]) -> None:
    _wake.set()


def expired(approvals: list[dict]) -> None:
    _wake.set()


# --- the log ---------------------------------------------------------------------------------

def _log(username: str, channel: str, kind: str, group_id: str, status: str, ref: str = "", detail: str = "") -> None:
    with db.connection() as conn:
        conn.execute(
            "INSERT INTO notify_log (id, username, channel, kind, group_id, ref, status, detail, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (db.new_id("nl"), username, channel, kind, group_id, ref, status, detail[:300], db.now_ms()),
        )


def _state(group_id: str, channel: str, kind: str) -> tuple[str, int, int]:
    """('sent' | 'failed' | '', failures so far, time of the last failure)."""
    with db.connection() as conn:
        rows = conn.execute("SELECT status, created_at, ref FROM notify_log WHERE group_id = ? AND channel = ? AND kind = ? ORDER BY created_at", (group_id, channel, kind)).fetchall()
    if any(row["status"] == "sent" for row in rows):
        return "sent", 0, 0
    failures = [row for row in rows if row["status"] == "failed"]
    return ("failed" if failures else ""), len(failures), failures[-1]["created_at"] if failures else 0


def _ref(group_id: str, channel: str) -> str:
    with db.connection() as conn:
        row = conn.execute("SELECT ref FROM notify_log WHERE group_id = ? AND channel = ? AND kind = 'request' AND status = 'sent'", (group_id, channel)).fetchone()
    return row["ref"] if row else ""


def _items(group_id: str) -> list[dict]:
    from backend import approvals

    return [approvals._public(row) for row in replies.group_rows(group_id)]


def _targets(username: str) -> list[tuple[str, dict]]:
    found = []
    for channel in SERVER_CHANNELS:
        row = prefs.get_row(username, channel)
        if row and row["enabled"] and row["verified_at"] and row["address"] and config.available()[channel]["send"]:
            found.append((channel, row))
    return found


def _attempt(username: str, channel: str, kind: str, group_id: str, action) -> bool:
    try:
        ref = action()
        _log(username, channel, kind, group_id, "sent", ref if isinstance(ref, str) else "")
        return True
    except Exception as exc:
        detail = f"{type(exc).__name__}: {exc}"
        log.warning("Could not send %s %s for %s: %s", channel, kind, group_id, detail)
        _log(username, channel, kind, group_id, "failed", detail=detail)
        if "21610" in detail:
            prefs.disable(username, channel)
        return False


# --- the worker ------------------------------------------------------------------------------

def tick(now: int | None = None) -> int:
    """Send what is due. Returns how many messages went out."""
    now = now or db.now_ms()
    sent = 0
    with db.connection() as conn:
        waiting = conn.execute(
            "SELECT group_id, username, MAX(source) AS source, MIN(created_at) AS created, MIN(expires_at) AS expires FROM approvals WHERE status = 'pending' GROUP BY group_id"
        ).fetchall()
    for group in waiting:
        sent += _due(dict(group), now)
    sent += _closing()
    return sent


def _due(group: dict, now: int) -> int:
    user, group_id = group["username"], group["group_id"]
    options = prefs.general(user)
    if group["source"] not in ("ui", "schedule") and not options["notify_api"]:
        return 0
    sent = 0
    for channel, row in _targets(user):
        channel_options = db.loads(row["options"], {})
        status, failures, last = _state(group_id, channel, "request")
        if status == "":
            if now < group["created"] + options["delay_seconds"] * 1000:
                continue
        elif status == "failed":
            if failures >= RETRIES or now - last < RETRY_AFTER_MS:
                continue
        else:
            half = group["created"] + (group["expires"] - group["created"]) // 2
            if options["remind"] and now >= half and _state(group_id, channel, "reminder")[0] == "" and _state(group_id, channel, "reminder")[1] < RETRIES:
                sent += _remind(user, channel, row, channel_options, group_id, group)
            continue
        items = _items(group_id)
        if _attempt(user, channel, "request", group_id, lambda: channels.send_request(channel, row["address"], items, group_id, channel_options)):
            sent += 1
    return sent


def _remind(user: str, channel: str, row, channel_options: dict, group_id: str, group: dict) -> int:
    pending = [item for item in _items(group_id) if item["status"] == "pending"]
    if not pending:
        return 0
    text = f"Reminder: still waiting for your answer on \"{messages.clip(pending[0]['summary'], 100)}\"{' and more' if len(pending) > 1 else ''}. It expires in about {messages.minutes_left(pending)} minutes; no answer counts as no."

    def action():
        if channel == "email":
            from backend.notify import email

            email.send_followup(row["address"], group_id, text, subject="Reminder: approval needed")
        else:
            channels.send_text(channel, row["address"], text, channel_options)
        return ""

    return int(_attempt(user, channel, "reminder", group_id, action))


def _closing() -> int:
    """After a request is answered or runs out: update Slack, and say so on email and SMS only when it ran out."""
    with db.connection() as conn:
        groups = conn.execute(
            "SELECT DISTINCT l.group_id, l.username FROM notify_log l WHERE l.kind = 'request' AND l.status = 'sent' "
            "AND NOT EXISTS (SELECT 1 FROM notify_log c WHERE c.group_id = l.group_id AND c.channel = l.channel AND c.kind = 'closed') "
            "AND NOT EXISTS (SELECT 1 FROM approvals a WHERE a.group_id = l.group_id AND a.status = 'pending')"
        ).fetchall()
    sent = 0
    for group in groups:
        items = _items(group["group_id"])
        if not items:
            continue
        ran_out = any(item["status"] == "expired" and item["decided_via"] == "system" for item in items)
        for channel, row in _targets(group["username"]):
            if _state(group["group_id"], channel, "request")[0] != "sent" or _state(group["group_id"], channel, "closed")[0] == "sent":
                continue
            ref = _ref(group["group_id"], channel)

            def action(channel=channel, row=row, ref=ref, items=items):
                if channel == "slack" and ref:
                    from backend.notify import slack

                    slack.update_message(ref, items)
                if ran_out and channel != "slack":
                    channels.send_text(channel, row["address"], messages.expiry_text(items), db.loads(row["options"], {}))
                return ""

            sent += int(_attempt(group["username"], channel, "closed", group["group_id"], action))
    return sent


def poll_replies() -> None:
    from backend.notify import email, sms

    for name, poll in (("email", email.poll), ("sms", sms.poll)):
        try:
            poll()
        except Exception as exc:
            log.warning("Could not check %s for replies: %s", name, exc)
    _ensure_slack_listener()


def _ensure_slack_listener() -> None:
    global _slack_thread
    if (_slack_thread and _slack_thread.is_alive()) or not config.available()["slack"]["reply"]:
        return
    try:
        import slack_sdk  # noqa: F401
    except ImportError:
        return
    from backend.notify import slack

    _slack_thread = threading.Thread(target=lambda: _guard(slack.listen), name="slack-listener", daemon=True)
    _slack_thread.start()


def _guard(listen) -> None:
    try:
        listen(_stop)
    except Exception:
        log.exception("The Slack connection stopped")


def _loop() -> None:
    last = 0.0
    while not _stop.is_set():
        try:
            tick()
            if time.monotonic() - last >= POLL_SECONDS:
                last = time.monotonic()
                poll_replies()
        except Exception:
            log.exception("Notification worker error")
        _wake.wait(5)
        _wake.clear()


def start() -> None:
    global _thread
    if _thread and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, name="notifier", daemon=True)
    _thread.start()


def stop() -> None:
    _stop.set()
    _wake.set()


def send_test(username: str, channel: str) -> dict:
    row = prefs.get_row(username, channel)
    if channel == "browser":
        return {"sent": False, "detail": "Browser notifications are shown by this page."}
    if not row or not row["verified_at"]:
        raise BadRequest("Verify this address first.")
    text = "This is a test from AgentFlow. Approval requests will arrive here." + (" You can answer them by replying." if config.available()[channel]["reply"] else "")
    try:
        channels.send_text(channel, row["address"], text, db.loads(row["options"], {}))
    except Exception as exc:
        raise BadRequest(f"It could not be sent: {exc}") from exc
    return {"sent": True}
