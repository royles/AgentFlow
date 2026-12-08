"""ASGI middleware: authenticate every /api and /mcp request and enforce roles.

The UI shell, `/.well-known/*` metadata and the `/oauth/*` endpoints are public;
they do their own checks. Bearer tokens are only accepted for the audience of the
surface they are sent to, so an `api` token cannot be replayed against `/mcp`.
Session cookies are only accepted under /api, never by /mcp.
"""

import hmac
import json
import re
from http.cookies import SimpleCookie

from backend import security
from backend.security import store
from backend.security.config import ADMIN_ROUTES, APP
from backend.settings import max_body_bytes

SESSION_COOKIE = f"{APP.lower()}_session"
CSRF_COOKIE = f"{APP.lower()}_csrf"
CSRF_HEADER = "x-csrf-token"
PUBLIC_API = {"/api/health", "/api/auth/session", "/api/auth/login", "/api/auth/logout", "/api/notify/twilio"}
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
_CORS_PATHS = re.compile(r"^/(mcp|\.well-known/.*|oauth/(token|register|revoke))$")
_CORS_HEADERS = [
    (b"access-control-allow-origin", b"*"),
    (b"access-control-allow-headers", b"Authorization, Content-Type, Mcp-Session-Id, Mcp-Protocol-Version, Last-Event-ID"),
    (b"access-control-allow-methods", b"GET, POST, DELETE, OPTIONS"),
    (b"access-control-expose-headers", b"WWW-Authenticate, Mcp-Session-Id"),
    (b"access-control-max-age", b"600"),
]


def surface_of(path: str) -> str | None:
    if path == "/mcp" or path.startswith("/mcp/"):
        return "mcp"
    if path == "/api" or path.startswith("/api/"):
        return "api"
    return None


def needs_admin(method: str, path: str) -> bool:
    return any(method in methods and pattern.match(path) for methods, pattern in ADMIN_ROUTES)


def headers_of(scope) -> dict[str, str]:
    return {key.decode("latin-1").lower(): value.decode("latin-1") for key, value in scope.get("headers") or []}


def cookies_of(headers: dict) -> dict[str, str]:
    jar = SimpleCookie()
    try:
        jar.load(headers.get("cookie", ""))
    except Exception:
        return {}
    return {key: morsel.value for key, morsel in jar.items()}


def bearer(headers: dict) -> str:
    value = headers.get("authorization", "")
    return value[7:].strip() if value[:7].lower() == "bearer " else ""


def base_url(headers: dict, scheme: str = "http") -> str:
    """The app's public URL: <PREFIX>_PUBLIC_URL, else what the proxy forwarded."""
    configured = security.env("PUBLIC_URL").rstrip("/")
    if configured:
        return configured
    proto = headers.get("x-forwarded-proto", "").split(",")[0].strip() or scheme
    host = headers.get("x-forwarded-host", "").split(",")[0].strip() or headers.get("host", "127.0.0.1")
    return f"{proto}://{host}"


def is_https(headers: dict, scheme: str) -> bool:
    return base_url(headers, scheme).startswith("https://")


class Denied(Exception):
    def __init__(self, status: int, detail: str, challenge: str = ""):
        super().__init__(detail)
        self.status, self.detail, self.challenge = status, detail, challenge


def _challenge(headers: dict, scheme: str, audience: str, error: str = "", description: str = "") -> str:
    parts = [f'resource_metadata="{base_url(headers, scheme)}/.well-known/oauth-protected-resource/{audience}"']
    if error:
        parts.append(f'error="{error}"')
    if description:
        parts.append(f'error_description="{description}"')
    if audience == "mcp" and error == "insufficient_scope":
        parts.append('scope="mcp"')
    return "Bearer " + ", ".join(parts)


def authenticate(surface: str, method: str, headers: dict, scheme: str) -> security.Principal:
    token = bearer(headers)
    if surface == "mcp" or token:
        return _from_token(token, surface, headers, scheme)
    session = store.get_session(cookies_of(headers).get(SESSION_COOKIE, ""))
    if session is None:
        raise Denied(401, "Sign in first.", _challenge(headers, scheme, "api"))
    roles = frozenset(r for r in session["roles"].split(",") if r)
    if "ux" not in roles:
        raise Denied(403, "This account is not allowed to use the web app.")
    if method not in SAFE_METHODS and not hmac.compare_digest(headers.get(CSRF_HEADER, ""), session["csrf"]):
        raise Denied(403, "The request was missing its CSRF token. Reload the page and try again.")
    return security.Principal(session["username"], roles, "ux", "session")


def _from_token(token: str, audience: str, headers: dict, scheme: str) -> security.Principal:
    if not token:
        raise Denied(401, f"{audience.upper()} requests need an Authorization: Bearer token.", _challenge(headers, scheme, audience))
    row = store.find_token(token, ("pat", "access"))
    if row is None:
        raise Denied(401, "The token is unknown, expired or revoked.", _challenge(headers, scheme, audience, "invalid_token"))
    if audience not in row["audience"].split(","):
        raise Denied(401, f"This token is not for {audience.upper()}.", _challenge(headers, scheme, audience, "invalid_token"))
    roles = frozenset(r for r in row["roles"].split(",") if r)
    if audience not in roles:
        raise Denied(
            403, f"User {row['username']} does not have the {audience} role.",
            _challenge(headers, scheme, audience, "insufficient_scope"),
        )
    return security.Principal(row["username"], roles, audience, "oauth" if row["kind"] == "access" else "token", row["client_id"])


async def _respond(send, status: int, body: dict | None, extra: list | None = None) -> None:
    payload = json.dumps(body).encode() if body is not None else b""
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(payload)).encode()), *(extra or [])]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": payload})


class SecurityMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path, method = scope["path"], scope["method"]
        headers = headers_of(scope)
        cors = bool(_CORS_PATHS.match(path)) and "origin" in headers
        if cors and method == "OPTIONS":
            return await _respond(send, 204, None, _CORS_HEADERS)
        if cors:
            send = _with_headers(send, _CORS_HEADERS)
        surface = surface_of(path)
        if surface is None or path in PUBLIC_API:
            return await self.app(scope, receive, send)
        if not security.enabled():
            principal = security.Principal("", frozenset(store.ROLES), surface, "none")
        else:
            try:
                principal = authenticate(surface, method, headers, scope.get("scheme", "http"))
                if needs_admin(method, path) and not principal.is_admin:
                    raise Denied(403, "Only an admin can do that.")
            except Denied as denied:
                extra = [(b"www-authenticate", denied.challenge.encode())] if denied.challenge else []
                return await _respond(send, denied.status, {"detail": denied.detail}, extra)
        token = security.set_current(principal)
        try:
            await self.app(scope, receive, send)
        finally:
            security.reset_current(token)


def _with_headers(send, extra: list):
    async def wrapped(message):
        if message["type"] == "http.response.start":
            message = {**message, "headers": [*message.get("headers", []), *extra]}
        await send(message)

    return wrapped


class _TooLarge(Exception):
    pass


class BodyLimitMiddleware:
    """Refuse a request body above the limit before anything reads it, so one caller cannot fill the server's memory."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        limit = max_body_bytes()
        declared = headers_of(scope).get("content-length", "")
        if declared.isdigit() and int(declared) > limit:
            return await _respond(send, 413, {"detail": f"The request is larger than {limit // (1024 * 1024)} MB."})
        seen = 0
        started = False

        async def counted():
            nonlocal seen
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > limit:
                    raise _TooLarge()
            return message

        async def watching(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, counted, watching)
        except _TooLarge:
            if not started:
                await _respond(send, 413, {"detail": f"The request is larger than {limit // (1024 * 1024)} MB."})


_SECURITY_HEADERS = [
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"SAMEORIGIN"),
    (b"referrer-policy", b"same-origin"),
    (b"content-security-policy", b"frame-ancestors 'self'; base-uri 'self'; object-src 'none'"),
]


class HeadersMiddleware:
    """Headers every response should carry, and no caching of API answers, which hold people's runs and settings."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        api = surface_of(scope["path"]) is not None

        async def wrapped(message):
            if message["type"] == "http.response.start":
                present = {key.lower() for key, _ in message.get("headers", [])}
                extra = [item for item in _SECURITY_HEADERS if item[0] not in present]
                if api and b"cache-control" not in present:
                    extra.append((b"cache-control", b"no-store"))
                message = {**message, "headers": [*message.get("headers", []), *extra]}
            await send(message)

        await self.app(scope, receive, wrapped)
