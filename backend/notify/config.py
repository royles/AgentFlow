"""Where and how messages are delivered: mail servers, Slack and Twilio.

Each value can come from an AGENTFLOW_* environment variable (the usual way on
Cloudera AI, as a project secret) or be saved by an admin on the Notifications
page. Saved values win. They are kept in the data directory with owner-only
permissions, and the API never sends a secret back: it only says one is set.
"""

import json
import os
import threading

from backend.errors import BadRequest
from backend.settings import data_dir, env

FIELDS = {
    "smtp_host": "", "smtp_port": "587", "smtp_security": "starttls", "smtp_user": "", "smtp_password": "", "smtp_from": "",
    "imap_host": "", "imap_port": "993", "imap_security": "ssl", "imap_user": "", "imap_password": "", "imap_folder": "INBOX",
    "slack_bot_token": "", "slack_app_token": "", "slack_api_url": "https://slack.com/api",
    "twilio_account_sid": "", "twilio_auth_token": "", "twilio_sms_from": "", "twilio_whatsapp_from": "",
    "twilio_api_url": "https://api.twilio.com",
    "public_url": "",
}
SECRETS = {"smtp_password", "imap_password", "slack_bot_token", "slack_app_token", "twilio_auth_token"}
CHOICES = {"smtp_security": ("starttls", "ssl", "none"), "imap_security": ("ssl", "none")}
PORTS = {"smtp_port", "imap_port"}

_lock = threading.Lock()


def _path():
    return data_dir() / "notify_settings.json"


def _stored() -> dict:
    try:
        data = json.loads(_path().read_text())
    except (FileNotFoundError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def load() -> dict:
    stored = _stored()
    values = {}
    for key, default in FIELDS.items():
        values[key] = str(stored.get(key) or env(key.upper(), default) or default)
    return values


def get(key: str) -> str:
    return load()[key]


def public() -> dict:
    values = load()
    return {key: ("" if key in SECRETS else value) for key, value in values.items()} | {
        "secrets_set": {key: bool(values[key]) for key in SECRETS},
        "channels": available(values),
    }


def available(values: dict | None = None) -> dict:
    """Which channels can send, and which can also take replies."""
    v = values or load()
    return {
        "email": {"send": bool(v["smtp_host"] and v["smtp_from"]), "reply": bool(v["imap_host"] and v["imap_user"] and v["imap_password"])},
        "slack": {"send": bool(v["slack_bot_token"]), "reply": bool(v["slack_bot_token"] and v["slack_app_token"])},
        "sms": {"send": bool(v["twilio_account_sid"] and v["twilio_auth_token"] and (v["twilio_sms_from"] or v["twilio_whatsapp_from"])),
                "reply": bool(v["twilio_account_sid"] and v["twilio_auth_token"] and (v["twilio_sms_from"] or v["twilio_whatsapp_from"]))},
    }


def save_update(payload: dict) -> dict:
    """Apply an admin's changes. A blank secret keeps the saved one; list a name in `clear` to remove it."""
    if not isinstance(payload, dict):
        raise BadRequest("Settings must be an object.")
    with _lock:
        stored = _stored()
        for key in payload.get("clear") or []:
            if key in SECRETS:
                stored.pop(key, None)
        for key in FIELDS:
            if key not in payload:
                continue
            value = str(payload[key] if payload[key] is not None else "").strip()
            if key in SECRETS and not value:
                continue
            if key in CHOICES and value and value not in CHOICES[key]:
                raise BadRequest(f"{key} must be one of: {', '.join(CHOICES[key])}.")
            if key in PORTS and value and not (value.isdigit() and 0 < int(value) < 65536):
                raise BadRequest(f"{key} must be a port number.")
            if key.endswith("_url") and value and not value.startswith(("http://", "https://")):
                raise BadRequest(f"{key} must start with http:// or https://.")
            stored[key] = value
        path = _path()
        temp = path.with_suffix(".tmp")
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as handle:
            json.dump(stored, handle, indent=2)
        os.replace(temp, path)
    return public()
