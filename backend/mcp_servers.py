"""External MCP servers whose tools agents can call.

An admin registers a server by its Streamable HTTP URL, with optional headers
(such as `Authorization: Bearer ...`). Header values are secrets: they are kept
in the database and never sent back to the browser, only their names.

Agents refer to a server's tools as `mcp:<server id>` (all of its tools) or
`mcp:<server id>/<tool name>` (one tool). A tool listing is kept for an hour, so
agents do not ask the server again on every run. It is fetched again when the
connection drops, when the server is saved or tested, or when the hour is up.
"""

import asyncio
import re
import socket
import logging
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from contextlib import AsyncExitStack, asynccontextmanager
from urllib.parse import urlsplit

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from backend import db, media, security
from backend.builtin_tools import Tool
from backend.errors import BadRequest, NotFound

log = logging.getLogger(__name__)
LIST_TTL = 60 * 60
CALL_TIMEOUT = 120
# Reaching a server and opening a session should take seconds. A server that has not answered by then is not going to,
# so the agent hears about it quickly instead of after the full call timeout, and does not keep trying.
CONNECT_TIMEOUT = 15
CLOSE_TIMEOUT = 5
# After a server fails to answer, calls to it fail at once for this long, so one dead server does not hold every agent for minutes.
COOLDOWN_SECONDS = 60
# A test only lists tools, so it gives up sooner (within TEST_TIMEOUT + 10 seconds) and says why,
# before a caller such as a hub times out waiting for the answer.
TEST_TIMEOUT = 20
MAX_RESULT_CHARS = 20_000
_HEADER_NAME = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_cache: dict[str, tuple[float, list[dict]]] = {}
_cache_lock = threading.Lock()
# Servers whose last connection failed. The next listing fetches again instead of using the hour-long cache.
_needs_refresh: set[str] = set()
_unreachable: dict[str, tuple[float, str]] = {}


class Unreachable(BadRequest):
    """The server did not answer in time or could not be reached; trying again straight away will not help."""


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
    _drop_tools(server_id)
    return get(server_id)


def delete(server_id: str) -> None:
    with db.connection() as conn:
        if not conn.execute("DELETE FROM mcp_servers WHERE id = ?", (server_id,)).rowcount:
            raise NotFound("No such MCP server.")
    _drop_tools(server_id)


def _drop_tools(server_id: str) -> None:
    with _cache_lock:
        _cache.pop(server_id, None)
        _needs_refresh.discard(server_id)


# --- talking to a server -----------------------------------------------------------------------

@asynccontextmanager
async def _client(row, read: float = CALL_TIMEOUT):
    headers = db.loads(row["headers"], {})
    timeout = httpx2.Timeout(min(30.0, read), connect=min(10.0, read), read=read)
    async with httpx2.AsyncClient(headers=headers, timeout=timeout) as http:
        async with Client(streamable_http_client(row["url"], http_client=http, terminate_on_close=False)) as client:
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
            raise Unreachable(f"MCP server {row['name']} did not answer within {int(limit)}s ({type(detail).__name__}). "
                              f"Check that AgentFlow can reach {row['url']} from where it runs.") from None
        if isinstance(detail, httpx2.ConnectError):
            raise Unreachable(_redact(f"MCP server {row['name']} could not be reached at {row['url']}: {detail}", row)) from None
        raise BadRequest(_redact(f"MCP server {row['name']} failed: {type(detail).__name__}: {detail}", row)) from None


async def _list(row, read: float = CALL_TIMEOUT) -> list[dict]:
    stack = AsyncExitStack()
    try:
        try:
            client = await asyncio.wait_for(stack.enter_async_context(_client(row, read)), CONNECT_TIMEOUT)
        except TimeoutError:
            raise Unreachable(f"MCP server {row['name']} did not open a session within {CONNECT_TIMEOUT}s. "
                              f"Check that AgentFlow can reach {row['url']} from where it runs.") from None
        result = await client.list_tools()
    finally:
        try:
            await asyncio.wait_for(stack.aclose(), CLOSE_TIMEOUT)
        except BaseException as problem:
            if isinstance(problem, (KeyboardInterrupt, SystemExit)):
                raise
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
    refresh = False
    with _cache_lock:
        refresh = server_id in _needs_refresh
    if cached and not fresh and not refresh and time.monotonic() - cached[0] < LIST_TTL:
        return cached[1]
    try:
        tools = _run(_list(row, read), row, read + 10)
    except Unreachable:
        if cached:
            # One attempt after a dropped connection. The list already in hand stands, and the next dropped call tries again.
            with _cache_lock:
                _needs_refresh.discard(server_id)
            return cached[1]
        raise
    with _cache_lock:
        _cache[server_id] = (time.monotonic(), tools)
        _needs_refresh.discard(server_id)
    return tools


async def _call(row, name: str, arguments: dict) -> str:
    stack = AsyncExitStack()
    started = time.monotonic()
    opened = called = started
    try:
        try:
            client = await asyncio.wait_for(stack.enter_async_context(_client(row)), CONNECT_TIMEOUT)
        except TimeoutError:
            raise Unreachable(f"MCP server {row['name']} did not open a session within {CONNECT_TIMEOUT}s. "
                              f"Check that AgentFlow can reach {row['url']} from where it runs.") from None
        opened = time.monotonic()
        try:
            result = await asyncio.wait_for(client.call_tool(name, arguments), CALL_TIMEOUT)
            called = time.monotonic()
        except TimeoutError:
            raise Unreachable(f"The tool {name} on MCP server {row['name']} did not finish within {CALL_TIMEOUT}s.") from None
    finally:
        # The answer is already in hand (or the call failed); do not let a session that is slow to close hold the agent.
        try:
            await asyncio.wait_for(stack.aclose(), CLOSE_TIMEOUT)
        except BaseException as problem:
            if isinstance(problem, (KeyboardInterrupt, SystemExit)):
                raise
        closed = time.monotonic()
        if closed - started > 5:
            log.warning("slow MCP call %s on %s: open %.1fs, call %.1fs, close %.1fs", name, row["name"],
                        opened - started, called - opened, closed - called)
    parts, files = media.from_blocks(result.content)
    if not parts and result.structured_content is not None:
        parts.append(db.dumps(result.structured_content))
    text = "\n".join(parts) or ("(an image was returned)" if files else "(no content)")
    if result.is_error:
        text = f"Error: {text}"
    return media.ToolText(text[:MAX_RESULT_CHARS], files)


def call_tool(server_id: str, name: str, arguments: dict) -> str:
    row = _row(server_id)
    if not row["enabled"]:
        raise BadRequest(f"MCP server {row['name']} is turned off.")
    with _cache_lock:
        down = _unreachable.get(server_id)
    if down and time.monotonic() < down[0]:
        wait = int(down[0] - time.monotonic()) + 1
        raise BadRequest(f"{down[1]} It is not being tried again for another {wait}s. Do not call this server's tools again now: "
                         "carry on without it and say what you could not get.")
    try:
        text = _run(_call(row, name, arguments), row)
    except Unreachable as exc:
        with _cache_lock:
            _unreachable[server_id] = (time.monotonic() + COOLDOWN_SECONDS, str(exc))
            _needs_refresh.add(server_id)
        raise BadRequest(f"{exc} Do not retry it now: carry on without it and say what you could not get.") from None
    with _cache_lock:
        _unreachable.pop(server_id, None)
    return text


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


def resolve(ref: str, read: float | None = None) -> list[Tool]:
    """The tools behind an `mcp:<server>` or `mcp:<server>/<tool>` reference."""
    server_id, _, only = ref[4:].partition("/")
    row = _row(server_id)
    if not row["enabled"]:
        return []
    found = []
    for item in list_tools(server_id, read=read if read is not None else CALL_TIMEOUT):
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
