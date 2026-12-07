"""Images and other files a tool returns, kept with the run so they can be shown inline."""

import base64
import binascii

from backend import db, security
from backend.errors import NotFound

MAX_BYTES = 8_000_000
MAX_PER_RUN = 24
SHOWN = ("image/png", "image/jpeg", "image/gif", "image/webp")


class ToolText(str):
    """A tool's text result that also carries the files it returned: [(mime, bytes)]."""

    media: list

    def __new__(cls, text: str, media: list | None = None):
        item = super().__new__(cls, text)
        item.media = media or []
        return item


def from_blocks(blocks) -> tuple[list[str], list[tuple[str, bytes]]]:
    """Text lines and (mime, bytes) files from the content blocks of an MCP result."""
    lines, files = [], []
    for block in blocks or []:
        kind = getattr(block, "type", "")
        text = getattr(block, "text", None)
        if text is not None:
            lines.append(text)
            continue
        if kind == "resource":
            resource = getattr(block, "resource", None)
            if resource is not None and getattr(resource, "text", None) is not None:
                lines.append(resource.text)
                continue
            block = resource
        data, mime = getattr(block, "data", None) or getattr(block, "blob", None), getattr(block, "mime_type", None) or getattr(block, "mimeType", None)
        if data and mime in SHOWN:
            try:
                raw = base64.b64decode(data, validate=False)
            except (binascii.Error, ValueError):
                raw = b""
            if raw and len(raw) <= MAX_BYTES:
                files.append((mime, raw))
                continue
        lines.append(f"[{kind or 'content'}]")
    return lines, files


def save(run_id: str, step_id: str, files: list[tuple[str, bytes]]) -> list[dict]:
    kept = []
    with db.connection() as conn:
        have = conn.execute("SELECT COUNT(*) FROM media WHERE run_id = ?", (run_id,)).fetchone()[0]
        for mime, raw in files[: max(0, MAX_PER_RUN - have)]:
            media_id = db.new_id("img")
            conn.execute("INSERT INTO media (id, run_id, step_id, mime, data, created_at) VALUES (?, ?, ?, ?, ?, ?)", (media_id, run_id, step_id, mime, raw, db.now_ms()))
            kept.append({"id": media_id, "mime": mime})
    return kept


def get(media_id: str) -> tuple[str, bytes]:
    where, params = ("1 = 1", ()) if security.is_admin() else ("r.username = ?", (security.current_user(),))
    with db.connection() as conn:
        row = conn.execute(f"SELECT m.mime, m.data FROM media m JOIN runs r ON r.id = m.run_id WHERE m.id = ? AND {where}", (media_id, *params)).fetchone()
    if row is None:
        raise NotFound("No such image.")
    return row["mime"], bytes(row["data"])
