"""Answering a request from a message: read the reply strictly, check who sent it, then decide.

Replies use four words: accept, review (followed by what to change), always and
reject. Anything else is not guessed at: nothing is decided and the sender is
asked to try again. A reply to a message about several actions can answer them
one per line ("1 accept", "2 reject") or all at once with a single word.
"""

import logging
import re

from backend import approvals, db
from backend.errors import BadRequest
from backend.notify import prefs

log = logging.getLogger("agentflow")

HELP = 'Reply with one word: accept, review (then what to change), always, or reject. For several actions, answer one per line, like "1 accept" and "2 reject".'
_LINE = re.compile(r"^\s*(?:(\d{1,2})\s*[.):\-]?\s+)?(accept|review|always(?:\s+accept)?|reject)\b[\s.!:,\-]*(.*?)\s*$", re.IGNORECASE)
_STOP = re.compile(r"^(>|On .{5,120} wrote:|-{2,}\s*Original Message|From:|Sent from my|_{5,})", re.IGNORECASE)
_WORD = {"accept": "accept", "review": "review", "always": "always_accept", "always accept": "always_accept", "reject": "reject"}
OPT_OUT = {"stop", "stopall", "unsubscribe", "cancel", "end", "quit"}


class Unclear(Exception):
    pass


def _lines(text: str) -> list[str]:
    lines = []
    for line in str(text or "").replace("\r", "").split("\n"):
        if line.strip() == "--" or _STOP.match(line.strip()):
            break
        if line.strip():
            lines.append(line.strip())
    return lines[:12]


def parse(text: str, count: int) -> list[tuple[int, str, str]]:
    """Return (position, decision, note) for each action answered, positions counted from 1. Raises Unclear."""
    entries: list[dict] = []
    for line in _lines(text):
        found = _LINE.match(line)
        if not found:
            if entries and entries[-1]["decision"] == "review":
                entries[-1]["parts"].append(line)
                continue
            raise Unclear("I could not tell what you meant.")
        index, word, rest = found.groups()
        decision = _WORD[re.sub(r"\s+", " ", word.lower())]
        position = int(index) if index else None
        if decision != "review" and rest:
            raise Unclear("Please send just the one word, so nothing is decided by mistake.")
        if decision == "review" and not rest:
            raise Unclear("Review needs what to change, for example: review make it shorter.")
        if position is not None and not 1 <= position <= count:
            raise Unclear(f"There is no action {position}: this message has {count}.")
        if position is None and count > 1 and decision == "review":
            raise Unclear("Say which action to review, for example: 1 review make it shorter.")
        entries.append({"position": position, "decision": decision, "parts": [rest] if decision == "review" else []})
    if not entries:
        raise Unclear("I could not tell what you meant.")
    everyone = [entry for entry in entries if entry["position"] is None]
    named = [entry for entry in entries if entry["position"] is not None]
    if everyone and (len(everyone) > 1 or named):
        raise Unclear("Those answers contradict each other.")
    seen = [entry["position"] for entry in named]
    if len(seen) != len(set(seen)):
        raise Unclear("An action was answered twice.")
    chosen = [{**everyone[0], "position": position} for position in range(1, count + 1)] if everyone else named
    return [(entry["position"], entry["decision"], " ".join(" ".join(entry["parts"]).split())) for entry in sorted(chosen, key=lambda item: item["position"])]


def _normal(channel: str, address: str) -> str:
    value = str(address or "").strip()
    if channel == "email":
        match = re.search(r"<([^>]+)>", value)
        return (match.group(1) if match else value).strip().lower()
    if channel == "sms":
        return re.sub(r"[^\d+]", "", value.replace("whatsapp:", ""))
    return value.upper() if channel == "slack" else value


def sender_is(username: str, channel: str, sender: str) -> bool:
    row = prefs.get_row(username, channel)
    return bool(row and row["verified_at"] and row["address"] and _normal(channel, row["address"]) == _normal(channel, sender))


def group_rows(group_id: str) -> list:
    with db.connection() as conn:
        return conn.execute("SELECT * FROM approvals WHERE group_id = ? ORDER BY created_at, id", (group_id,)).fetchall()


def _scope(row) -> str:
    scopes = db.loads(row["grant_scopes"], [])
    return "tool" if "tool" in scopes else (scopes[0] if scopes else "exact")


def answer(channel: str, sender: str, text: str, group_id: str) -> str:
    """Apply a reply to the actions in a group. Returns the message to send back."""
    rows = group_rows(group_id)
    if not rows:
        return "That request no longer exists."
    username = rows[0]["username"]
    if not sender_is(username, channel, sender):
        log.warning("Ignored a reply to %s from an address that is not verified for its owner", group_id)
        return ""
    try:
        choices = parse(text, len(rows))
    except Unclear as exc:
        return f"{exc} {HELP}"
    done, notes = [], []
    for position, decision, note in choices:
        row = rows[position - 1]
        try:
            result = approvals.decide(row["id"], decision, note, None, _scope(row), 30, actor=username, via=channel, trusted=True)
            done.append(f"{position}: {_PHRASE[result['status']]}")
        except BadRequest as exc:
            notes.append(f"{position}: {exc}")
    return "Recorded. " + "; ".join(done + notes) if done else " ".join(notes) or HELP


_PHRASE = {"accepted": "accepted", "rejected": "rejected", "revised": "sent back with your comments"}


def latest_group(username: str, channel: str) -> str:
    """The newest request still waiting that was sent to this person on this channel."""
    with db.connection() as conn:
        row = conn.execute(
            "SELECT l.group_id FROM notify_log l WHERE l.username = ? AND l.channel = ? AND l.kind = 'request' AND l.status = 'sent' "
            "AND EXISTS (SELECT 1 FROM approvals a WHERE a.group_id = l.group_id AND a.status = 'pending') ORDER BY l.created_at DESC LIMIT 1",
            (username, channel),
        ).fetchone()
    return row["group_id"] if row else ""


def handle_text(channel: str, sender: str, text: str) -> str:
    """A reply that names no request (a text message, a Slack message): it answers the newest one."""
    username = prefs.user_for_address(channel, _normal(channel, sender))
    if not username:
        return ""
    first = text.strip().lower().strip("!. ")
    if channel == "sms" and first in OPT_OUT:
        prefs.disable(username, channel)
        return ""
    group = latest_group(username, channel)
    if not group:
        return "Nothing is waiting for you right now."
    return answer(channel, sender, text, group)
