"""Tools every agent can be given, without connecting anything.

Each tool is a name, a description the model reads, a JSON Schema for its
arguments, and a function that returns text. The functions never raise for a
bad argument: they return an error message the model can read and recover from.
"""

import ast
import html
import ipaddress
import json
import math
import operator
import re
import socket
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from backend import egress
from backend.settings import allow_private_urls

MAX_FETCH_BYTES = 2_000_000
MAX_FETCH_CHARS = 20_000
MAX_REDIRECTS = 5

# Tests replace this to serve pages without a network.
_transport: httpx.BaseTransport | None = None


@dataclass
class Tool:
    ref: str
    name: str
    description: str
    parameters: dict
    run: object  # Callable[[dict, RunContext], str]
    source: str = "builtin"
    title: str = ""
    annotations: dict = field(default_factory=dict)

    def spec(self) -> dict:
        return {"name": self.name, "description": self.description, "parameters": self.parameters}

    def public(self) -> dict:
        return {
            "ref": self.ref, "name": self.name, "title": self.title or self.name, "description": self.description,
            "parameters": self.parameters, "source": self.source, "annotations": self.annotations,
        }


class ToolError(Exception):
    """A tool could not do what it was asked; the message goes back to the model."""


# --- calculator --------------------------------------------------------------------------------

_BINARY = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: operator.pow,
}
_UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_FUNCTIONS = {
    "sqrt": math.sqrt, "log": math.log, "log10": math.log10, "exp": math.exp, "sin": math.sin, "cos": math.cos,
    "tan": math.tan, "abs": abs, "round": round, "min": min, "max": max, "floor": math.floor, "ceil": math.ceil,
}
_CONSTANTS = {"pi": math.pi, "e": math.e}
# Whole numbers past this size take the worker minutes and gigabytes to build, and a tool call cannot be killed once started.
MAX_INT_BITS = 4096


def _bounded(value):
    if isinstance(value, int) and value.bit_length() > MAX_INT_BITS:
        raise ToolError("The result is too large.")
    return value


def _evaluate(node):
    if isinstance(node, ast.Expression):
        return _evaluate(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.Name) and node.id in _CONSTANTS:
        return _CONSTANTS[node.id]
    if isinstance(node, ast.BinOp) and type(node.op) in _BINARY:
        left, right = _evaluate(node.left), _evaluate(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 1000:
            raise ToolError("Exponents above 1000 are not allowed.")
        if isinstance(node.op, ast.Pow) and isinstance(left, int) and isinstance(right, int) and right > 0 and abs(left).bit_length() * right > MAX_INT_BITS:
            raise ToolError("The result is too large.")
        return _bounded(_BINARY[type(node.op)](left, right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
        return _UNARY[type(node.op)](_evaluate(node.operand))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCTIONS and not node.keywords:
        return _FUNCTIONS[node.func.id](*[_evaluate(arg) for arg in node.args])
    raise ToolError("Only numbers, + - * / // % **, parentheses, pi, e and " + ", ".join(sorted(_FUNCTIONS)) + " are allowed.")


def calculator(args: dict, _ctx=None) -> str:
    expression = str(args.get("expression") or "").strip()
    if not expression or len(expression) > 500:
        return "Error: send an expression of 1 to 500 characters."
    try:
        value = _evaluate(ast.parse(expression, mode="eval"))
    except (ToolError, SyntaxError, ValueError, TypeError, ZeroDivisionError, OverflowError, RecursionError, MemoryError) as exc:
        return f"Error: {exc}"
    if isinstance(value, float) and value.is_integer() and abs(value) < 1e15:
        value = int(value)
    return f"{expression} = {value}"


# --- current time ------------------------------------------------------------------------------

def current_time(args: dict, _ctx=None) -> str:
    name = str(args.get("timezone") or "UTC").strip() or "UTC"
    try:
        zone = ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return f"Error: unknown time zone {name!r}. Use an IANA name such as Europe/London."
    moment = datetime.now(zone)
    return json.dumps({"timezone": name, "iso": moment.isoformat(timespec="seconds"), "weekday": moment.strftime("%A")})


# --- http fetch --------------------------------------------------------------------------------

def check_public_host(host: str | None) -> None:
    """Refuse loopback, private, link-local (cloud metadata) and multicast addresses."""
    if allow_private_urls():
        return
    if not host:
        raise ToolError("The address has no host name.")
    try:
        found = {item[4][0] for item in socket.getaddrinfo(host, None)}
    except socket.gaierror as exc:
        raise ToolError(f"Could not find {host}: {exc.strerror or exc}") from exc
    for text in found:
        address = ipaddress.ip_address(text.split("%")[0])
        address = getattr(address, "ipv4_mapped", None) or address
        if not address.is_global or address.is_multicast:
            raise ToolError(f"{host} is on a private network address, so it was not fetched (AGENTFLOW_ALLOW_PRIVATE_URLS).")


def html_to_text(raw: str) -> tuple[str, str]:
    title_match = re.search(r"<title[^>]*>(.*?)</title>", raw, re.IGNORECASE | re.DOTALL)
    title = html.unescape(title_match.group(1)).strip() if title_match else ""
    text = re.sub(r"<(script|style|noscript|svg|nav|footer|header)[^>]*>.*?</\1>", " ", raw, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<br\s*/?>|</(p|div|li|h[1-6]|tr|section|article)>", "\n", text, flags=re.IGNORECASE)
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return title, text.strip()


def http_fetch(args: dict, _ctx=None) -> str:
    url = str(args.get("url") or "").strip()
    if "://" not in url:
        url = "https://" + url
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return "Error: send an http or https address."
    if parts.username or parts.password:
        return "Error: addresses with a user name or password are not allowed."
    reason = egress.fetch_blocked(_ctx, url)
    if reason:
        return f"Error: {reason}"
    try:
        with httpx.Client(transport=_transport, timeout=httpx.Timeout(30.0, connect=10.0), follow_redirects=False,
                          headers={"User-Agent": "AgentFlow/0.1 (+http_fetch)"}) as client:
            for _ in range(MAX_REDIRECTS + 1):
                check_public_host(urlsplit(url).hostname)
                with client.stream("GET", url) as response:
                    if response.is_redirect and response.headers.get("location"):
                        url = urljoin(url, response.headers["location"])
                        if urlsplit(url).scheme not in ("http", "https"):
                            return "Error: the page redirected to an address that is not http or https."
                        continue
                    data = bytearray()
                    for part in response.iter_bytes():
                        data += part
                        if len(data) > MAX_FETCH_BYTES:
                            break
                    ctype = response.headers.get("content-type", "").split(";")[0].strip().lower()
                    text = bytes(data[:MAX_FETCH_BYTES]).decode(response.encoding or "utf-8", errors="replace")
                    title = ""
                    if "html" in ctype or "<html" in text[:2000].lower():
                        title, text = html_to_text(text)
                    elif ctype and not (ctype.startswith("text/") or "json" in ctype or "xml" in ctype):
                        return f"Error: {url} returned {ctype}, which is not text."
                    clipped = len(text) > MAX_FETCH_CHARS
                    return json.dumps({
                        "url": url, "status": response.status_code, "title": title,
                        "text": text[:MAX_FETCH_CHARS] + ("\n[truncated]" if clipped else ""),
                    }, ensure_ascii=False)
            return f"Error: more than {MAX_REDIRECTS} redirects."
    except ToolError as exc:
        return f"Error: {exc}"
    except httpx.HTTPError as exc:
        return f"Error: could not fetch {url}: {exc}"


# --- shared notes (a blackboard for the agents in one run) -------------------------------------

def notes_write(args: dict, ctx) -> str:
    key = str(args.get("key") or "").strip()[:80]
    value = str(args.get("value") or "")[:8000]
    if not key:
        return "Error: send a key."
    ctx.write_note(key, value)
    return f"Saved note {key!r} for the other agents in this run."


def notes_read(args: dict, ctx) -> str:
    key = str(args.get("key") or "").strip()
    notes = ctx.read_notes()
    if key:
        return notes.get(key, f"No note called {key!r}. Notes: {', '.join(notes) or 'none'}.")
    return json.dumps(notes, ensure_ascii=False) if notes else "No notes yet."


BUILTINS: dict[str, Tool] = {
    tool.ref: tool
    for tool in [
        Tool("calculator", "calculator", "Evaluate an arithmetic expression exactly, such as (1250 * 0.2) + sqrt(16).",
             {"type": "object", "properties": {"expression": {"type": "string", "description": "The expression to evaluate."}}, "required": ["expression"]},
             calculator, title="Calculator", annotations={"readOnlyHint": True}),
        Tool("current_time", "current_time", "The current date and time in a time zone.",
             {"type": "object", "properties": {"timezone": {"type": "string", "description": "IANA time zone, such as Europe/London. Default UTC."}}},
             current_time, title="Current time", annotations={"readOnlyHint": True}),
        Tool("http_fetch", "http_fetch", "Download a public web page or text file and return its readable text (up to 20,000 characters).",
             {"type": "object", "properties": {"url": {"type": "string", "description": "The http or https address."}}, "required": ["url"]},
             http_fetch, title="Fetch a web page", annotations={"readOnlyHint": True, "openWorldHint": True}),
        Tool("notes_write", "notes_write", "Save a note that every other agent in this run can read. Use it to share findings, decisions or open questions.",
             {"type": "object", "properties": {"key": {"type": "string"}, "value": {"type": "string"}}, "required": ["key", "value"]},
             notes_write, title="Write a shared note"),
        Tool("notes_read", "notes_read", "Read the notes other agents in this run have shared. Without a key, returns them all.",
             {"type": "object", "properties": {"key": {"type": "string"}}},
             notes_read, title="Read shared notes", annotations={"readOnlyHint": True}),
    ]
}
