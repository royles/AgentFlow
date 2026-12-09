"""Tools every agent can be given, without connecting anything.

Each tool is a name, a description the model reads, a JSON Schema for its
arguments, and a function that returns text. The functions never raise for a
bad argument: they return an error message the model can read and recover from.
"""

import ast
import html
import ipaddress
import json
import logging
import math
import operator
import re
import socket
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from backend import egress, search_settings
from backend.settings import allow_private_urls, search_max_per_hour, search_max_per_run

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
    always_ask: bool = False  # A person must accept every call, whatever the agent's settings, and cannot give a standing permission.
    screen: object = None  # Callable[[dict], str]: why a call must not be made at all, or "". Checked before anyone is asked.

    def spec(self) -> dict:
        return {"name": self.name, "description": self.description, "parameters": self.parameters}

    def public(self) -> dict:
        return {
            "ref": self.ref, "name": self.name, "title": self.title or self.name, "description": self.description,
            "parameters": self.parameters, "source": self.source, "annotations": self.annotations, "always_ask": self.always_ask,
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


# --- web search (SerpApi) ----------------------------------------------------------------------

SERPAPI_URL = "https://serpapi.com/search.json"
MAX_RESULTS = 10


class _HideKey(logging.Filter):
    """httpx logs every request address, and SerpApi takes its key in the address."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = re.sub(r"api_key=[^&\s\"']+", "api_key=***", str(record.getMessage()))
        record.args = ()
        return True


logging.getLogger("httpx").addFilter(_HideKey())


def _clip(value, size: int) -> str:
    return " ".join(str(value or "").split())[:size]


MAX_QUERY = 300
CACHE_SECONDS = 3600
_searched: dict = {}
_recent: deque = deque()
_search_lock = threading.Lock()

# Words a person would not want to send to an outside service. Matching is deliberately broad: a refused search can be reworded.
_SENSITIVE = [
    ("an email address", re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")),
    ("a key or token", re.compile(r"\b(?:sk|pk|rk|xox[abprs]|gh[pousr]|glpat|AKIA|ASIA|AIza|ya29)[-_.A-Za-z0-9]{8,}")),
    ("a password or secret", re.compile(r"\b(?:password|passwd|passphrase|passcode|secret|api[ _-]?key|access[ _-]?key|token|bearer|private[ _-]?key|pin)\b\s*(?:is|was|=|:)\s*\S+", re.I)),
    ("an address with a password in it", re.compile(r"\w+://[^\s/:@]+:[^\s/@]+@")),
    ("a private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY")),
    ("a national insurance number", re.compile(r"\b[A-CEGHJ-PR-TW-Z]{2}\s?\d{2}\s?\d{2}\s?\d{2}\s?[A-D]\b", re.I)),
    ("a social security number", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
]
_NUMBER = re.compile(r"\+?\d[\d\s().-]{7,}\d")
_YEAR = re.compile(r"\b(?:19|20)\d{2}\b")
_LONG_WORD = re.compile(r"[A-Za-z0-9+/_=-]{28,}")
_ADDRESS = re.compile(r"\b(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})\b")


def _looks_like_token(word: str) -> bool:
    """Random-looking: many digits, or upper case, lower case and a digit together. Long hyphenated words and titles are not."""
    digits = sum(ch.isdigit() for ch in word)
    return digits >= 6 or (digits >= 1 and any(ch.isupper() for ch in word) and any(ch.islower() for ch in word))


def _has_ip_address(text: str) -> bool:
    """A real address, not a version number such as 3.12.1.0."""
    return any(all(int(part) <= 255 for part in found.groups()) and int(found.group(1)) >= 10 for found in _ADDRESS.finditer(text))


def search_text(args: dict) -> str:
    """The exact words sent to the search service: what the person is shown to confirm."""
    return _clip(args.get("query"), MAX_QUERY)


def _stored_secrets() -> list[str]:
    from backend import model_settings
    from backend.notify import config

    values = [search_settings.api_key()]
    try:
        cfg = model_settings.load()
        values += [cfg[provider][field] for provider, fields in model_settings.SECRET_FIELDS.items() for field in fields]
        values += [config.load()[name] for name in config.SECRETS]
    except Exception:
        pass
    return [value for value in values if value and len(value) >= 6]


def search_refusal(args: dict) -> str:
    """Why this query must not be sent, or "". Personal, secret and protected details stay out of an outside service."""
    text = search_text(args)
    if not text:
        return "Send a search query."
    for label, pattern in _SENSITIVE:
        if pattern.search(text):
            return f"The query looks like it contains {label}."
    if any(_looks_like_token(word) for word in _LONG_WORD.findall(text)):
        return "The query looks like it contains a key or token."
    if _has_ip_address(text):
        return "The query looks like it contains an IP address."
    for found in _NUMBER.finditer(_YEAR.sub(" ", text)):
        if len(re.sub(r"\D", "", found.group())) >= 9:
            return "The query contains a long number, such as a phone, account or card number."
    lowered = text.lower()
    if any(secret.lower() in lowered for secret in _stored_secrets()):
        return "The query contains a saved key or password."
    return ""


def _allow_search(ctx, key) -> str:
    """"" when a search may be made now, else why not. Counts it against the run and hourly limits."""
    now = time.monotonic()
    with _search_lock:
        while _recent and now - _recent[0] > 3600:
            _recent.popleft()
        per_hour = search_max_per_hour()
        if per_hour and len(_recent) >= per_hour:
            return f"the limit of {per_hour} searches an hour (AGENTFLOW_SEARCH_MAX_PER_HOUR) has been reached. Try again later"
        if ctx is not None:
            used = getattr(ctx, "searches", 0)
            if used >= search_max_per_run():
                return f"this run has already made its {search_max_per_run()} searches (AGENTFLOW_SEARCH_MAX_PER_RUN). Work with what you have"
            ctx.searches = used + 1
        _recent.append(now)
    return ""


def web_search(args: dict, _ctx=None) -> str:
    refusal = search_refusal(args)
    if refusal:
        return f"Error: not sent. {refusal} Search with general words only; never include personal, secret or protected information."
    query = search_text(args)
    key = search_settings.api_key()
    if not key:
        return "Error: web search is not set up. An admin can add a SerpApi key on the Access page."
    try:
        wanted = max(1, min(int(args.get("num") or 5), MAX_RESULTS))
    except (TypeError, ValueError):
        wanted = 5
    params = {"engine": "google", "q": query, "num": wanted}
    country = str(args.get("country") or "").strip().lower()
    if re.fullmatch(r"[a-z]{2}", country):
        params["gl"] = country
    cache_key = (query.lower(), wanted, country)
    with _search_lock:
        hit = _searched.get(cache_key)
    if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
        return hit[1]
    waiting = _allow_search(_ctx, cache_key)
    if waiting:
        return f"Error: web search is limited and {waiting}."
    try:
        with httpx.Client(transport=_transport, timeout=httpx.Timeout(30.0, connect=10.0), headers={"User-Agent": "AgentFlow/0.1 (+web_search)"}) as client:
            response = client.get(SERPAPI_URL, params={**params, "api_key": key})
        try:
            data = response.json()
        except ValueError:
            data = {}
    except httpx.HTTPError as exc:
        return search_settings.redact(f"Error: web search could not be reached: {type(exc).__name__}")
    if not isinstance(data, dict):
        data = {}
    if response.status_code in (401, 403) or "invalid api key" in str(data.get("error", "")).lower():
        return "Error: SerpApi refused the key. An admin can replace it on the Access page."
    if response.status_code == 429:
        return "Error: SerpApi says the search limit has been reached. Try again later."
    if data.get("error") and not data.get("organic_results"):
        return search_settings.redact(f"Error: {_clip(data['error'], 200)}")
    if response.status_code >= 400:
        return f"Error: SerpApi returned HTTP {response.status_code}."
    results = [
        {"title": _clip(item.get("title"), 200), "url": item.get("link", ""), "snippet": _clip(item.get("snippet"), 400), "date": item.get("date", "")}
        for item in (data.get("organic_results") or [])[:wanted] if isinstance(item, dict) and item.get("link")
    ]
    box = data.get("answer_box") if isinstance(data.get("answer_box"), dict) else {}
    answer = _clip(box.get("answer") or box.get("snippet") or box.get("result"), 500)
    out = {"query": query, "results": results}
    if answer:
        out["answer"] = answer
    text = json.dumps(out, ensure_ascii=False) if results or answer else json.dumps({"query": query, "results": [], "note": "No results. Try different words."})
    with _search_lock:
        if len(_searched) > 200:
            _searched.clear()
        _searched[cache_key] = (time.monotonic(), text)
    return text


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
        Tool("web_search", "web_search",
             "Search the web (Google, through SerpApi) and return the top results: title, address and a snippet. Use http_fetch on a result to read the page. "
             "The search is limited and billed, and the person is asked to confirm each one: use it only when the answer cannot come from the request, your other tools or what you already know.",
             {"type": "object", "properties": {"query": {"type": "string", "description": "What to search for."},
                                               "num": {"type": "integer", "description": "How many results, 1 to 10. Default 5."},
                                               "country": {"type": "string", "description": "Optional two-letter country code, such as gb or us."}},
              "required": ["query"]},
             web_search, title="Search the web", annotations={"readOnlyHint": True, "openWorldHint": True}, always_ask=True, screen=search_refusal),
        Tool("notes_write", "notes_write", "Save a note that every other agent in this run can read. Use it to share findings, decisions or open questions.",
             {"type": "object", "properties": {"key": {"type": "string"}, "value": {"type": "string"}}, "required": ["key", "value"]},
             notes_write, title="Write a shared note"),
        Tool("notes_read", "notes_read", "Read the notes other agents in this run have shared. Without a key, returns them all.",
             {"type": "object", "properties": {"key": {"type": "string"}}},
             notes_read, title="Read shared notes", annotations={"readOnlyHint": True}),
    ]
}
