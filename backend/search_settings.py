"""The SerpApi key the web_search tool uses.

An admin saves it on the Access page, or it comes from AGENTFLOW_SERPAPI_KEY (or SERPAPI_API_KEY) as a project secret. A saved key wins. It is kept
in the data directory with owner-only permissions. The API never sends it back: it only says whether one is set, and where it came from.
"""

import json
import os
import threading

from backend.errors import BadRequest
from backend.settings import data_dir, env

MAX_KEY = 200
_lock = threading.Lock()


def _path():
    return data_dir() / "search_settings.json"


def _saved() -> str:
    try:
        stored = json.loads(_path().read_text())
    except (FileNotFoundError, ValueError):
        return ""
    return str(stored.get("serpapi_key") or "").strip() if isinstance(stored, dict) else ""


def _environment() -> str:
    return env("SERPAPI_KEY") or os.environ.get("SERPAPI_API_KEY", "").strip()


def api_key() -> str:
    return _saved() or _environment()


def public() -> dict:
    saved, environment = bool(_saved()), bool(_environment())
    return {"api_key_set": saved or environment, "source": "saved" if saved else "environment" if environment else "none"}


def save_update(payload: dict) -> dict:
    """A blank key keeps the saved one. `"clear": true` removes it."""
    if not isinstance(payload, dict):
        raise BadRequest("Settings must be an object.")
    key = str(payload.get("api_key") or "").strip()
    if key and (len(key) > MAX_KEY or any(ch.isspace() or ord(ch) < 33 or ord(ch) > 126 for ch in key)):
        raise BadRequest("That does not look like a SerpApi key.")
    with _lock:
        if payload.get("clear"):
            _path().unlink(missing_ok=True)
        elif key:
            path = _path()
            temp = path.with_suffix(".tmp")
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as handle:
                json.dump({"serpapi_key": key}, handle)
            os.replace(temp, path)
    return public()


def redact(text: str) -> str:
    key = api_key()
    return text.replace(key, "***") if key else text
