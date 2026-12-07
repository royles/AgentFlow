"""Each person's notification choices, and proof that an address is theirs.

Browser notifications need nothing stored but the choice. Email, Slack and
SMS or WhatsApp each need an address, which is only used once the person has
typed back a code sent to it, so nobody can have requests sent to someone else.
"""

import hmac
import re

from backend import db
from backend.errors import BadRequest
from backend.notify import config, signing

CHANNELS = ("browser", "email", "slack", "sms")
ADDRESS = {
    "email": re.compile(r"^[^@\s<>]{1,64}@[^@\s<>]{1,255}\.[A-Za-z]{2,}$"),
    "slack": re.compile(r"^[UW][A-Z0-9]{6,20}$"),
    "sms": re.compile(r"^\+[1-9]\d{6,14}$"),
}
GENERAL_DEFAULTS = {"delay_seconds": 60, "remind": True, "notify_api": False}
DELAYS = (0, 30, 60, 300)
CODE_MINUTES = 10
RESEND_SECONDS = 30
MAX_ATTEMPTS = 5


def get_row(username: str, channel: str):
    with db.connection() as conn:
        return conn.execute("SELECT * FROM notify_prefs WHERE username = ? AND channel = ?", (username, channel)).fetchone()


def general(username: str) -> dict:
    row = get_row(username, "general")
    stored = db.loads(row["options"], {}) if row else {}
    return {key: type(default)(stored.get(key, default)) if not isinstance(default, bool) else bool(stored.get(key, default)) for key, default in GENERAL_DEFAULTS.items()}


def set_general(username: str, payload: dict) -> dict:
    current = general(username)
    if "delay_seconds" in payload:
        delay = int(payload["delay_seconds"])
        if delay not in DELAYS:
            raise BadRequest(f"delay_seconds must be one of: {', '.join(map(str, DELAYS))}.")
        current["delay_seconds"] = delay
    for key in ("remind", "notify_api"):
        if key in payload:
            current[key] = bool(payload[key])
    _save(username, "general", enabled=0, address="", verified=None, options=current)
    return current


def _save(username: str, channel: str, enabled: int, address: str, verified, options: dict) -> None:
    with db.connection() as conn:
        conn.execute(
            "INSERT INTO notify_prefs (username, channel, enabled, address, verified_at, options) VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(username, channel) DO UPDATE SET enabled = excluded.enabled, address = excluded.address, verified_at = excluded.verified_at, options = excluded.options",
            (username, channel, enabled, address, verified, db.dumps(options)),
        )


def public(username: str) -> dict:
    avail = config.available()
    channels = {}
    for channel in CHANNELS:
        row = get_row(username, channel)
        options = db.loads(row["options"], {}) if row else {}
        verified = bool(row and (channel == "browser" or row["verified_at"]))
        channels[channel] = {
            "enabled": bool(row and row["enabled"] and verified), "address": row["address"] if row else "", "verified": verified,
            "options": options, "available": {"send": True, "reply": False} if channel == "browser" else avail[channel],
        }
    return {"channels": channels, "settings": general(username)}


def set_channel(username: str, channel: str, payload: dict) -> dict:
    if channel not in CHANNELS:
        raise BadRequest("Unknown channel.")
    row = get_row(username, channel)
    address = str(payload.get("address", row["address"] if row else "") or "").strip()
    options = db.loads(row["options"], {}) if row else {}
    if channel == "sms" and "kind" in payload:
        if payload["kind"] not in ("sms", "whatsapp"):
            raise BadRequest("kind must be sms or whatsapp.")
        options["kind"] = payload["kind"]
    if channel != "browser":
        if channel == "email":
            address = address.lower()
        if address and not ADDRESS[channel].match(address):
            raise BadRequest({"email": "Enter an email address.", "slack": "Enter your Slack member ID, such as U01ABCDEF2.", "sms": "Enter the number with its country code, such as +447700900123."}[channel])
    changed = bool(row) and address != row["address"]
    verified = None if (changed or not row) else row["verified_at"]
    wants = bool(payload.get("enabled", row["enabled"] if row else False))
    if channel == "browser":
        verified = db.now_ms()
    elif wants and not verified:
        wants = False
    _save(username, channel, int(wants), address, verified, options)
    return public(username)["channels"][channel]


def disable(username: str, channel: str) -> None:
    row = get_row(username, channel)
    if row:
        _save(username, channel, 0, row["address"], row["verified_at"], db.loads(row["options"], {}))


def user_for_address(channel: str, address: str) -> str:
    """Whoever has verified this address on this channel, for replies that name no request."""
    with db.connection() as conn:
        rows = conn.execute("SELECT username, address FROM notify_prefs WHERE channel = ? AND verified_at IS NOT NULL AND enabled = 1", (channel,)).fetchall()
    from backend.notify.replies import _normal

    for row in rows:
        if _normal(channel, row["address"]) == address:
            return row["username"]
    return ""


def start_verification(username: str, channel: str) -> dict:
    from backend.notify import channels

    row = get_row(username, channel)
    if channel == "browser" or not row or not row["address"]:
        raise BadRequest("Save an address first.")
    if not config.available()[channel]["send"]:
        raise BadRequest("This channel is not set up on this server yet. Ask an admin to add its delivery settings.")
    stamp = db.now_ms()
    with db.connection() as conn:
        old = conn.execute("SELECT expires_at FROM notify_codes WHERE username = ? AND channel = ?", (username, channel)).fetchone()
        if old and old["expires_at"] - CODE_MINUTES * 60_000 > stamp - RESEND_SECONDS * 1000:
            raise BadRequest(f"A code was just sent. Wait {RESEND_SECONDS} seconds before asking for another.")
        code = signing.new_code()
        conn.execute(
            "INSERT INTO notify_codes (username, channel, address, code_hash, expires_at, attempts) VALUES (?, ?, ?, ?, ?, 0) "
            "ON CONFLICT(username, channel) DO UPDATE SET address = excluded.address, code_hash = excluded.code_hash, expires_at = excluded.expires_at, attempts = 0",
            (username, channel, row["address"], signing.hash_code(username, channel, row["address"], code), stamp + CODE_MINUTES * 60_000),
        )
    channels.send_text(channel, row["address"], f"Your AgentFlow verification code is {code}. It works for {CODE_MINUTES} minutes. If you did not ask for it, ignore this message.", db.loads(row["options"], {}))
    return {"sent": True, "minutes": CODE_MINUTES}


def confirm(username: str, channel: str, code: str) -> dict:
    row = get_row(username, channel)
    with db.connection() as conn:
        saved = conn.execute("SELECT * FROM notify_codes WHERE username = ? AND channel = ?", (username, channel)).fetchone()
        if not row or not saved or saved["expires_at"] < db.now_ms():
            raise BadRequest("That code has expired. Ask for a new one.")
        if saved["attempts"] >= MAX_ATTEMPTS:
            raise BadRequest("Too many tries. Ask for a new code.")
        conn.execute("UPDATE notify_codes SET attempts = attempts + 1 WHERE username = ? AND channel = ?", (username, channel))
        good = saved["address"] == row["address"] and hmac.compare_digest(saved["code_hash"], signing.hash_code(username, channel, row["address"], str(code or "").strip()))
        if good:
            conn.execute("DELETE FROM notify_codes WHERE username = ? AND channel = ?", (username, channel))
    if not good:
        raise BadRequest("That code is not right.")
    if user_for_address(channel, __import__("backend.notify.replies", fromlist=["_normal"])._normal(channel, row["address"])) not in ("", username):
        raise BadRequest("That address is already used by another account.")
    _save(username, channel, 1, row["address"], db.now_ms(), db.loads(row["options"], {}))
    return public(username)["channels"][channel]
