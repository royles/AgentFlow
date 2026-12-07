"""SMS and WhatsApp through Twilio.

Sending and reading replies both use Twilio's REST API, so nothing needs to
reach this server. If it can be reached (AGENTFLOW_PUBLIC_URL is set) Twilio can
also post replies to /api/notify/twilio, which are accepted only with a valid
signature. WhatsApp accepts free-form messages only within 24 hours of the
person's last message to the number, so they should send it a word first.
"""

import base64
import hashlib
import hmac
import logging
import re
from datetime import datetime, timedelta, timezone

import httpx

from backend import db
from backend.notify import config, messages, prefs, replies

log = logging.getLogger("agentflow")


def _auth():
    return (config.get("twilio_account_sid"), config.get("twilio_auth_token"))


def _url(path: str) -> str:
    return f"{config.get('twilio_api_url').rstrip('/')}/2010-04-01/Accounts/{config.get('twilio_account_sid')}/{path}"


def _numbers(options: dict | None) -> tuple[str, str]:
    """(from, kind) for this person's chosen kind of message."""
    kind = (options or {}).get("kind", "sms")
    if kind == "whatsapp":
        number = config.get("twilio_whatsapp_from")
        return (f"whatsapp:{number}" if number and not number.startswith("whatsapp:") else number), "whatsapp"
    return config.get("twilio_sms_from"), "sms"


def send_text(address: str, text: str, options: dict | None = None) -> str:
    sender, kind = _numbers(options)
    if not sender:
        raise RuntimeError(f"No Twilio {kind} number is set up.")
    to = f"whatsapp:{address}" if kind == "whatsapp" else address
    reply = httpx.post(_url("Messages.json"), data={"To": to, "From": sender, "Body": messages.clip(text, 1500)}, auth=_auth(), timeout=20)
    data = reply.json() if reply.headers.get("content-type", "").startswith("application/json") else {}
    if reply.status_code >= 300:
        raise RuntimeError(f"Twilio error {data.get('code', reply.status_code)}: {data.get('message', 'could not send')}")
    return data.get("sid", "")


def send_request(address: str, items: list[dict], group_id: str, options: dict | None = None) -> str:
    return send_text(address, messages.short_request(items, config.available()["sms"]["reply"]), options)


def _handle(sender: str, body: str, sent_at: datetime | None) -> str:
    username = prefs.user_for_address("sms", replies._normal("sms", sender))
    if not username:
        return ""
    group = replies.latest_group(username, "sms")
    if sent_at and group:
        with db.connection() as conn:
            row = conn.execute("SELECT created_at FROM notify_log WHERE group_id = ? AND channel = 'sms' AND kind = 'request'", (group,)).fetchone()
        if row and sent_at.timestamp() * 1000 < row["created_at"] - 60_000:
            return ""
    return replies.handle_text("sms", sender, body)


def poll() -> int:
    if not config.available()["sms"]["reply"]:
        return 0
    handled = 0
    since = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")
    for number in {config.get("twilio_sms_from"), config.get("twilio_whatsapp_from")} - {""}:
        for form in (number, f"whatsapp:{number.removeprefix('whatsapp:')}"):
            reply = httpx.get(_url("Messages.json"), params={"To": form, "DateSent>": since, "PageSize": 50}, auth=_auth(), timeout=20)
            if reply.status_code >= 300:
                continue
            for item in reply.json().get("messages", []):
                if item.get("direction") != "inbound" or _seen(item["sid"]):
                    continue
                _mark_seen(item["sid"])
                sent_at = _parse_date(item.get("date_sent") or item.get("date_created"))
                answer = _handle(item.get("from", ""), item.get("body", ""), sent_at)
                handled += 1
                if answer:
                    try:
                        send_text(item["from"].removeprefix("whatsapp:"), answer, {"kind": "whatsapp" if item["from"].startswith("whatsapp:") else "sms"})
                    except Exception:
                        log.exception("Could not confirm a texted answer")
    return handled


def _parse_date(text: str):
    try:
        return datetime.strptime(text, "%a, %d %b %Y %H:%M:%S %z")
    except (TypeError, ValueError):
        return None


def _seen(sid: str) -> bool:
    with db.connection() as conn:
        return conn.execute("SELECT 1 FROM notify_log WHERE kind = 'inbound' AND ref = ?", (sid,)).fetchone() is not None


def _mark_seen(sid: str) -> None:
    with db.connection() as conn:
        conn.execute("INSERT INTO notify_log (id, username, channel, kind, ref, status, created_at) VALUES (?, '', 'sms', 'inbound', ?, 'seen', ?)", (db.new_id("nl"), sid, db.now_ms()))


def valid_signature(url: str, params: dict, signature: str) -> bool:
    data = url + "".join(f"{key}{params[key]}" for key in sorted(params))
    expected = base64.b64encode(hmac.new(config.get("twilio_auth_token").encode(), data.encode(), hashlib.sha1).digest()).decode()
    return bool(signature) and hmac.compare_digest(expected, signature)


def webhook(url: str, params: dict, signature: str) -> str | None:
    """A reply posted by Twilio. None means the signature is wrong; otherwise the confirmation text."""
    if not config.get("twilio_auth_token") or not valid_signature(url, params, signature):
        return None
    sid = params.get("MessageSid", "")
    if sid and _seen(sid):
        return ""
    if sid:
        _mark_seen(sid)
    return _handle(params.get("From", ""), params.get("Body", ""), None)


def e164(text: str) -> bool:
    return bool(re.match(r"^\+[1-9]\d{6,14}$", text))
