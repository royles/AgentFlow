"""Keeps an agent from sending data out through a link it made up.

A model must not build web addresses that carry data (for example a chart-image URL with the numbers in its query string): opening
or showing one sends that data to a third party. Addresses are allowed only when a person or a tool supplied them.
"""

import re
from urllib.parse import urlsplit

from backend import settings

URL = re.compile(r"https?://[^\s<>\"'`\])}]+", re.IGNORECASE)
TRAILING = ".,;:!?*_"
# Services that turn a link into a picture or document of the data in it.
RENDERERS = ("quickchart.io", "image-charts.com", "chart.googleapis.com", "chart.apis.google.com", "chartgo.com", "imgur.com", "i.imgur.com", "postimg.cc")
MAX_QUERY = 120
REMOVED = "[link removed]"


def urls_in(text: str) -> list[str]:
    return [item.rstrip(TRAILING) for item in URL.findall(text or "")]


def _norm(url: str) -> str:
    return url.split("#", 1)[0].rstrip("/").lower()


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def _listed(host: str, hosts: tuple | list) -> bool:
    return any(host == item or host.endswith("." + item) for item in hosts)


def carries_data(url: str) -> bool:
    query = urlsplit(url).query
    return len(query) > MAX_QUERY or bool(re.search(r"%7b|%22|[{\[]", query, re.IGNORECASE))


def _seen(text_parts: list[str]) -> set[str]:
    found = set()
    for part in text_parts:
        found.update(_norm(item) for item in urls_in(part))
    return found


def person_text(ctx) -> list[str]:
    return [ctx.request, *[turn["input"] for turn in ctx.history]]


def fetch_blocked(ctx, url: str) -> str:
    """Why http_fetch may not open this address, or "" when it may. Only an address a person wrote, one on a page already read in this
    run, or one on the administrator's list is opened, so the model cannot invent an address that carries data out."""
    host = _host(url)
    if _listed(host, settings.fetch_allowed_hosts()):
        return ""
    if ctx is None:
        return ""
    allowed = _seen(person_text(ctx)) | _seen(ctx.pages())
    if _norm(url) in allowed:
        return ""
    return (f"Blocked: {host or 'that address'} was not given by the user or found on a page you have read. Do not make up or build web addresses, "
            "and never put data in one. Use the tools you have, or tell the user what you could not get.")


def argument_blocked(ctx, arguments) -> str:
    """Why a tool call is refused: an address in its arguments that no person or tool supplied."""
    seen = None
    for text in _strings(arguments):
        for url in urls_in(text):
            if seen is None:
                seen = _seen([*person_text(ctx), *ctx.provenance()])
            if _norm(url) not in seen or _listed(_host(url), RENDERERS):
                return (f"Blocked: this call contains the address {url[:80]}, which no one gave you and no tool returned. Do not make up web addresses "
                        "or put data in them; use what the tools return, and tell the user what you could not do.")
    return ""


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _strings(item)


def scrub(ctx, text: str) -> tuple[str, list[str]]:
    """The text with made-up or data-carrying addresses removed, and the hosts removed."""
    if not text or "http" not in text.lower():
        return text, []
    known = _seen([*person_text(ctx), *ctx.provenance()])
    removed: list[str] = []

    def swap(match: re.Match) -> str:
        raw = match.group(0)
        url = raw.rstrip(TRAILING)
        tail = raw[len(url):]
        host = _host(url)
        if _listed(host, RENDERERS) or carries_data(url) or (_norm(url) not in known and not _listed(host, settings.fetch_allowed_hosts())):
            removed.append(host or url[:40])
            return REMOVED + tail
        return raw

    return URL.sub(swap, text), removed
