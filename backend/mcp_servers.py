"""External MCP servers whose tools agents can call.

An admin registers a server by its Streamable HTTP URL, with optional headers
(such as `Authorization: Bearer ...`). Header values are secrets: they are kept
in the database and never sent back to the browser, only their names.

Agents refer to a server's tools as `mcp:<server id>` (all of its tools) or
`mcp:<server id>/<tool name>` (one tool). Tool listings are cached briefly so a
run does not list the same server for every step.
"""

import asyncio
import re
import socket
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from backend import db, security
from backend.builtin_tools import Tool
from backend.errors import BadRequest, NotFound

LIST_TTL = 60
CALL_TIMEOUT = 120
# A test only lists tools, so it gives up sooner (within TEST_TIMEOUT + 10 seconds) and says why,
# before a caller such as a hub times out waiting for the answer.
TEST_TIMEOUT = 20
MAX_RESULT_CHARS = 20_000
_HEADER_NAME = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_cache: dict[str, tuple[float, list[dict]]] = {}
_cache_lock = threading.Lock()


def public(row) -> dict:
    headers = db.loads(row["headers"], {})
    return {
        "id": row["id"], "name": row["name"], "url": row["url"], "enabled": bool(row["enabled"]),
        "header_names": sorted(headers), "owner": row["owner"], "created_at": row["created_at"],
    }


def _check(payload: dict, existing: dict | None = None) -> dict:
    name = " ".join(str(payload.get("name", existing["name"] if existing else "") or "").split())[:60]
    url = str(payload.get("url", existing["url"] if existing else "") or "").strip()
    if not name:
        raise BadRequest("Give the MCP server a name.")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise BadRequest("The MCP server URL must be an http or https address, such as https://example.com/mcp.")
    headers = db.loads(existing["headers"], {}) if existing else {}
    if isinstance(payload.get("headers"), dict):
        for key, value in payload["headers"].items():
            key = str(key).strip()
            if not _HEADER_NAME.match(key):
                raise BadRequest(f"{key!r} is not a valid header name.")
            if value is None or str(value).strip() == "":
                if payload.get("clear_headers") and key in payload["clear_headers"]:
                    headers.pop(key, None)
                continue
            headers[key] = str(value).strip()
    for key in payload.get("clear_headers") or []:
        headers.pop(str(key), None)
    return {"name": name, "url": url, "headers": headers, "enabled": bool(payload.get("enabled", existing["enabled"] if existing else True))}


def list_servers() -> list[dict]:
    with db.connection() as conn:
        return [public(row) for row in conn.execute("SELECT * FROM mcp_servers ORDER BY name")]


def _row(server_id: str):
    with db.connection() as conn:
        row = conn.execute("SELECT * FROM mcp_servers WHERE id = ?", (server_id,)).fetchone()
    if row is None:
        raise NotFound("No such MCP server.")
    return row


def get(server_id: str) -> dict:
    return public(_row(server_id))


def create(payload: dict) -> dict:
    clean = _check(payload)
    server_id = db.new_id("mcp")
    with db.connection() as conn:
        conn.execute(
            "INSERT INTO mcp_servers (id, name, url, headers, enabled, owner, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (server_id, clean["name"], clean["url"], db.dumps(clean["headers"]), int(clean["enabled"]), security.new_owner(), db.now_ms()),
        )
    return get(server_id)


def update(server_id: str, payload: dict) -> dict:
    row = _row(server_id)
    clean = _check(payload, dict(row))
    with db.connection() as conn:
        conn.execute(
            "UPDATE mcp_servers SET name = ?, url = ?, headers = ?, enabled = ? WHERE id = ?",
            (clean["name"], clean["url"], db.dumps(clean["headers"]), int(clean["enabled"]), server_id),
        )
    with _cache_lock:
        _cache.pop(server_id, None)
    return get(server_id)


def delete(server_id: str) -> None:
    with db.connection() as conn:
        if not conn.execute("DELETE FROM mcp_servers WHERE id = ?", (server_id,)).rowcount:
            raise NotFound("No such MCP server.")
    with _cache_lock:
        _cache.pop(server_id, None)


# --- talking to a server -----------------------------------------------------------------------

@asynccontextmanager
async def _client(row, read: float = CALL_TIMEOUT):
    headers = db.loads(row["headers"], {})
    async with httpx2.AsyncClient(headers=headers, timeout=httpx2.Timeout(min(30.0, read), read=read)) as http:
        async with Client(streamable_http_client(row["url"], http_client=http)) as client:
            yield client


def _redact(text: str, row) -> str:
    for value in db.loads(row["headers"], {}).values():
        if value:
            text = text.replace(value, "***")
    return text


def _run(coro, row, limit: float = CALL_TIMEOUT + 10):
    try:
        return asyncio.run(asyncio.wait_for(coro, limit))
    except BadRequest:
        raise
    except BaseException as exc:  # anyio wraps transport failures in exception groups
        detail = exc
        while isinstance(detail, BaseExceptionGroup) and detail.exceptions:
            detail = detail.exceptions[0]
        if isinstance(detail, (TimeoutError, httpx2.TimeoutException)):
            raise BadRequest(f"MCP server {row['name']} did not answer within {int(limit)}s ({type(detail).__name__}). "
                             f"Check that AgentFlow can reach {row['url']} from where it runs.") from None
        if isinstance(detail, httpx2.ConnectError):
            raise BadRequest(_redact(f"MCP server {row['name']} could not be reached at {row['url']}: {detail}", row)) from None
        raise BadRequest(_redact(f"MCP server {row['name']} failed: {type(detail).__name__}: {detail}", row)) from None


async def _list(row, read: float = CALL_TIMEOUT) -> list[dict]:
    async with _client(row, read) as client:
        result = await client.list_tools()
    tools = []
    for tool in result.tools:
        annotations = tool.annotations
        tools.append({
            "name": tool.name,
            "title": tool.title or (annotations.title if annotations else None) or tool.name,
            "description": (tool.description or "").strip(),
            "parameters": tool.input_schema or {"type": "object", "properties": {}},
            "annotations": {
                key: value for key, value in {
                    "readOnlyHint": getattr(annotations, "read_only_hint", None),
                    "destructiveHint": getattr(annotations, "destructive_hint", None),
                    "openWorldHint": getattr(annotations, "open_world_hint", None),
                }.items() if value is not None
            } if annotations else {},
        })
    return tools


def list_tools(server_id: str, fresh: bool = False, read: float = CALL_TIMEOUT) -> list[dict]:
    row = _row(server_id)
    with _cache_lock:
        cached = _cache.get(server_id)
    if cached and not fresh and time.monotonic() - cached[0] < LIST_TTL:
        return cached[1]
    tools = _run(_list(row, read), row, read + 10)
    with _cache_lock:
        _cache[server_id] = (time.monotonic(), tools)
    return tools


async def _call(row, name: str, arguments: dict) -> str:
    async with _client(row) as client:
        result = await client.call_tool(name, arguments)
    parts = []
    for block in result.content or []:
        text = getattr(block, "text", None)
        parts.append(text if text is not None else f"[{getattr(block, 'type', 'content')}]")
    if not parts and result.structured_content is not None:
        parts.append(db.dumps(result.structured_content))
    text = "\n".join(parts) or "(no content)"
    if result.is_error:
        text = f"Error: {text}"
    return text[:MAX_RESULT_CHARS]


def call_tool(server_id: str, name: str, arguments: dict) -> str:
    row = _row(server_id)
    if not row["enabled"]:
        raise BadRequest(f"MCP server {row['name']} is turned off.")
    return _run(_call(row, name, arguments), row)


def _proxy_for(url: str) -> str:
    """The proxy httpx would use for `url` from HTTP(S)_PROXY / NO_PROXY, without any password."""
    parts = urlsplit(url)
    if urllib.request.proxy_bypass(parts.hostname or ""):
        return ""
    proxy = urllib.request.getproxies().get(parts.scheme, "")
    if not proxy:
        return ""
    found = urlsplit(proxy)
    return f"{found.scheme}://{found.hostname}" + (f":{found.port}" if found.port else "")


def diagnose(url: str, wait: float = 5.0) -> str:
    """Where a connection to `url` gets stuck, seen from this app: proxy, name lookup, then TCP."""
    parts = urlsplit(url)
    host, port = parts.hostname or "", parts.port or (443 if parts.scheme == "https" else 80)
    notes = []
    proxy = _proxy_for(url)
    if proxy:
        notes.append(f"requests to {host} go through the proxy {proxy} (HTTPS_PROXY/HTTP_PROXY); if that proxy cannot reach "
                     f"{host}, add it to NO_PROXY")
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        addresses = sorted({item[4][0] for item in pool.submit(socket.getaddrinfo, host, port, 0, socket.SOCK_STREAM).result(wait)})
    except FutureTimeout:
        return "; ".join(notes + [f"looking up {host} took longer than {wait:.0f}s"])
    except OSError as exc:
        return "; ".join(notes + [f"{host} could not be looked up ({exc})"])
    finally:
        pool.shutdown(wait=False)
    notes.append(f"{host} resolves to {', '.join(addresses[:3])}")
    started = time.monotonic()
    try:
        with socket.create_connection((addresses[0], port), timeout=wait):
            notes.append(f"a TCP connection to port {port} opens in {int((time.monotonic() - started) * 1000)} ms")
    except OSError as exc:
        notes.append(f"no TCP connection to {addresses[0]}:{port} ({exc or 'timed out'})")
    return "; ".join(notes)


def test(server_id: str) -> dict:
    started = time.monotonic()
    try:
        tools = list_tools(server_id, fresh=True, read=TEST_TIMEOUT)
        return {"ok": True, "tools": tools, "latency_ms": int((time.monotonic() - started) * 1000), "detail": f"{len(tools)} tools."}
    except BadRequest as exc:
        detail = str(exc)
        try:
            found = diagnose(_row(server_id)["url"])
        except Exception as problem:  # the diagnosis only adds detail; the test result stands without it
            found = f"could not diagnose ({problem})"
        return {"ok": False, "tools": [], "latency_ms": int((time.monotonic() - started) * 1000),
                "detail": f"{detail} Seen from AgentFlow: {found}.", "diagnosis": found}


def _safe_name(server_name: str, tool_name: str) -> str:
    base = re.sub(r"[^A-Za-z0-9_]+", "_", server_name.lower()).strip("_")[:20] or "mcp"
    return f"{base}__{re.sub(r'[^A-Za-z0-9_-]+', '_', tool_name)}"[:64]


def resolve(ref: str) -> list[Tool]:
    """The tools behind an `mcp:<server>` or `mcp:<server>/<tool>` reference."""
    server_id, _, only = ref[4:].partition("/")
    row = _row(server_id)
    if not row["enabled"]:
        return []
    found = []
    for item in list_tools(server_id):
        if only and item["name"] != only:
            continue
        found.append(Tool(
            ref=f"mcp:{server_id}/{item['name']}", name=_safe_name(row["name"], item["name"]),
            description=(item["description"] or item["title"])[:1000] + f" (MCP server: {row['name']})",
            parameters=item["parameters"], source="mcp", title=item["title"], annotations=item["annotations"],
            run=lambda args, _ctx, _sid=server_id, _name=item["name"]: call_tool(_sid, _name, args),
        ))
    if only and not found:
        raise BadRequest(f"MCP server {row['name']} has no tool called {only!r}.")
    return found
