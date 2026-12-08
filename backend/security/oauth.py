"""A small OAuth 2.1 authorization server, so MCP clients can sign a user in.

It follows the MCP Authorization specification without an external identity
provider:

- `/.well-known/oauth-protected-resource/mcp` (RFC 9728) names this app as the
  authorization server for the `/mcp` resource. `/mcp` answers 401 with a
  `WWW-Authenticate` header pointing at it.
- `/.well-known/oauth-authorization-server` (RFC 8414) lists the endpoints.
- `/oauth/register` is dynamic client registration (RFC 7591) for public clients.
- `/oauth/authorize` asks the person for their user name and password, then
  returns an authorization code. PKCE with S256 is required.
- `/oauth/token` exchanges the code, or a refresh token, for an access token whose
  audience is `mcp` (or `api`, when that resource is asked for, RFC 8707).
  Refresh tokens rotate on every use.

Tokens are opaque and checked against `security.db`, so revoking one takes effect
at once. They are only accepted by this app, and never passed on to anything else.
"""

import base64
import hashlib
import html
import re
from urllib.parse import urlencode, urlparse

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from backend import security
from backend.errors import BadRequest
from backend.security import store
from backend.security.config import APP, CONSENT_NOTE
from backend.security.middleware import base_url, headers_of
from backend.security.routes import _Limiter, check_credentials, client_address

router = APIRouter()

# Registration is open to anyone who can reach the app, so one address may only register so many clients an hour.
_registrations = _Limiter(30, 3600)

_VERIFIER = re.compile(r"^[A-Za-z0-9\-._~]{43,128}$")
_SCHEME = re.compile(r"^[a-z][a-z0-9+.\-]*$")
_BLOCKED_SCHEMES = {"javascript", "data", "file", "vbscript", "about", "blob", "ftp", "ws", "wss"}
_LOOPBACK = {"localhost", "127.0.0.1", "::1", "[::1]"}


def _base(request: Request) -> str:
    return base_url(headers_of(request.scope), request.url.scheme)


def _seconds(name: str, default: int, unit: int) -> int:
    try:
        return max(1, int(security.env(name, str(default)))) * unit
    except ValueError:
        return default * unit


def _require_enabled() -> None:
    if not security.enabled():
        raise HTTPException(status_code=404, detail="Sign-in is turned off.")


def audience_for(resource: str, scope: str) -> str:
    """`mcp` or `api`, from the resource indicator or else the scope. Raises BadRequest for another resource."""
    if resource:
        path = urlparse(resource).path.rstrip("/")
        if path.endswith("/api"):
            return "api"
        if path.endswith("/mcp") or path == "":
            return "mcp"
        raise BadRequest("The resource must be this app's /mcp or /api.")
    scopes = set(scope.split())
    return "api" if "api" in scopes and "mcp" not in scopes else "mcp"


# --- metadata --------------------------------------------------------------------------------

@router.get("/.well-known/oauth-protected-resource")
@router.get("/.well-known/oauth-protected-resource/{audience}")
def protected_resource(request: Request, audience: str = "mcp") -> dict:
    _require_enabled()
    if audience not in store.AUDIENCES:
        raise HTTPException(status_code=404, detail="Not found.")
    base = _base(request)
    return {
        "resource": f"{base}/{audience}",
        "authorization_servers": [base],
        "scopes_supported": [audience],
        "bearer_methods_supported": ["header"],
        "resource_name": f"{APP} {audience.upper()}",
    }


@router.get("/.well-known/oauth-authorization-server")
@router.get("/.well-known/openid-configuration")
def authorization_server(request: Request) -> dict:
    _require_enabled()
    base = _base(request)
    return {
        "issuer": base,
        "authorization_endpoint": f"{base}/oauth/authorize",
        "token_endpoint": f"{base}/oauth/token",
        "registration_endpoint": f"{base}/oauth/register",
        "revocation_endpoint": f"{base}/oauth/revoke",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none"],
        "revocation_endpoint_auth_methods_supported": ["none"],
        "scopes_supported": list(store.AUDIENCES),
        "authorization_response_iss_parameter_supported": True,
    }


# --- registration ----------------------------------------------------------------------------

def check_redirect_uri(uri: str) -> str:
    uri = str(uri or "").strip()
    parsed = urlparse(uri)
    scheme = parsed.scheme.lower()
    if not uri or len(uri) > 2000 or parsed.fragment:
        raise BadRequest("Each redirect URI must be an absolute URI without a fragment.")
    if scheme == "https" and parsed.netloc:
        return uri
    if scheme == "http" and (parsed.hostname or "") in _LOOPBACK:
        return uri
    if scheme not in ("http", "https") and _SCHEME.match(scheme) and scheme not in _BLOCKED_SCHEMES:
        return uri  # a native app's private-use scheme (RFC 8252), such as cursor:// or vscode://
    raise BadRequest(f"{uri} is not allowed. Use https, http on localhost, or an app's own scheme.")


@router.post("/oauth/register", status_code=201)
async def register(request: Request):
    _require_enabled()
    address = client_address(request)
    if _registrations.blocked(address):
        return _error("slow_down", "Too many clients registered from this address. Try again later.", 429)
    _registrations.fail(address)
    try:
        payload = await request.json()
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        return _error("invalid_client_metadata", "Send the client metadata as a JSON object.")
    uris = payload.get("redirect_uris")
    if not isinstance(uris, list) or not 1 <= len(uris) <= 10:
        return _error("invalid_redirect_uri", "Send between 1 and 10 redirect_uris.")
    try:
        uris = [check_redirect_uri(uri) for uri in uris]
    except BadRequest as exc:
        return _error("invalid_redirect_uri", str(exc))
    name = " ".join(str(payload.get("client_name") or "MCP client").split())[:80]
    client = store.register_client(name, uris)
    return JSONResponse(
        {
            "client_id": client["client_id"], "client_id_issued_at": client["created_at"], "client_name": client["name"],
            "redirect_uris": client["redirect_uris"], "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"], "token_endpoint_auth_method": "none",
        },
        status_code=201,
    )


# --- authorization ---------------------------------------------------------------------------

def _redirect(uri: str, **params) -> RedirectResponse:
    joiner = "&" if urlparse(uri).query else "?"
    return RedirectResponse(uri + joiner + urlencode({k: v for k, v in params.items() if v}), status_code=303)


def _page(body: str, status: int = 200) -> HTMLResponse:
    page = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sign in to {html.escape(APP)}</title>
<style>
body{{font-family:system-ui,sans-serif;background:#f6f7f9;color:#1f2328;display:flex;justify-content:center;padding:48px 16px;margin:0}}
main{{background:#fff;border:1px solid #d8dee4;border-radius:12px;padding:28px;max-width:420px;width:100%}}
h1{{font-size:20px;margin:0 0 12px}} p{{line-height:1.5;margin:0 0 12px}} label{{display:block;font-weight:600;margin:14px 0 4px}}
input{{width:100%;box-sizing:border-box;padding:9px 10px;border:1px solid #c4ccd4;border-radius:6px;font-size:15px}}
.actions{{display:flex;gap:10px;margin-top:20px}} button{{padding:9px 16px;border-radius:6px;border:1px solid #c4ccd4;background:#fff;font-size:15px;cursor:pointer}}
button.primary{{background:#4f46e5;border-color:#4f46e5;color:#fff}} .error{{background:#fff0f0;border:1px solid #f3b4b4;padding:10px;border-radius:6px}}
.muted{{color:#59636e;font-size:14px}} code{{word-break:break-all}}
</style></head><body><main>{body}</main></body></html>"""
    return HTMLResponse(page, status_code=status, headers={
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'",
        "X-Frame-Options": "DENY", "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
    })


def _problem(message: str) -> HTMLResponse:
    return _page(f"<h1>This sign-in link does not work</h1><p class='error'>{html.escape(message)}</p>", 400)


def _validate(params: dict):
    """(client, redirect_uri, audience, error_response). Errors before the redirect URI is trusted are shown, not redirected."""
    client = store.get_client(params.get("client_id", ""))
    if client is None:
        return None, "", "", _problem("The application asking to sign in is not registered here. Ask it to connect again.")
    redirect_uri = params.get("redirect_uri", "")
    if not redirect_uri and len(client["redirect_uris"]) == 1:
        redirect_uri = client["redirect_uris"][0]
    if redirect_uri not in client["redirect_uris"]:
        return None, "", "", _problem("The redirect address does not match the one the application registered.")
    state = params.get("state", "")
    if params.get("response_type") != "code":
        return None, "", "", _redirect(redirect_uri, error="unsupported_response_type", state=state)
    if not params.get("code_challenge") or params.get("code_challenge_method") != "S256":
        return None, "", "", _redirect(redirect_uri, error="invalid_request", error_description="PKCE with S256 is required.", state=state)
    try:
        audience = audience_for(params.get("resource", ""), params.get("scope", ""))
    except BadRequest as exc:
        return None, "", "", _redirect(redirect_uri, error="invalid_target", error_description=str(exc), state=state)
    return client, redirect_uri, audience, None


_FIELDS = ("client_id", "redirect_uri", "state", "code_challenge", "code_challenge_method", "resource", "scope", "response_type")


def _form(client: dict, redirect_uri: str, audience: str, params: dict, error: str = "", username: str = "") -> HTMLResponse:
    hidden = "".join(
        f'<input type="hidden" name="{name}" value="{html.escape(params.get(name, ""))}">' for name in _FIELDS
    )
    surface = "MCP tools" if audience == "mcp" else "REST API"
    warning = f"<p class='error' role='alert'>{html.escape(error)}</p>" if error else ""
    body = f"""<h1>Sign in to {html.escape(APP)}</h1>
<p><strong>{html.escape(client['name'])}</strong> wants to use the {APP} {surface} as you.
{CONSENT_NOTE}</p>
<p class="muted">It will return to <code>{html.escape(urlparse(redirect_uri).scheme + '://' + (urlparse(redirect_uri).netloc or urlparse(redirect_uri).path))}</code>.
Only continue if you started this from that application.</p>
{warning}
<form method="post" action="/oauth/authorize">{hidden}
<label for="username">User name</label><input id="username" name="username" autocomplete="username" required value="{html.escape(username)}">
<label for="password">Password</label><input id="password" name="password" type="password" autocomplete="current-password" required>
<div class="actions"><button class="primary" type="submit" name="action" value="allow">Sign in and allow</button>
<button type="submit" name="action" value="deny" formnovalidate>Cancel</button></div></form>"""
    return _page(body, 400 if error else 200)


@router.get("/oauth/authorize")
def authorize_page(request: Request):
    _require_enabled()
    params = dict(request.query_params)
    client, redirect_uri, audience, problem = _validate(params)
    if problem is not None:
        return problem
    return _form(client, redirect_uri, audience, params)


@router.post("/oauth/authorize")
async def authorize(request: Request):
    _require_enabled()
    params = {key: str(value) for key, value in (await request.form()).items()}
    client, redirect_uri, audience, problem = _validate(params)
    if problem is not None:
        return problem
    state = params.get("state", "")
    if params.get("action") != "allow":
        return _redirect(redirect_uri, error="access_denied", state=state)
    username = params.get("username", "")
    try:
        user = check_credentials(username, params.get("password", ""), client_address(request))
    except BadRequest as exc:
        return _form(client, redirect_uri, audience, params, str(exc), username)
    if audience not in user["roles"].split(","):
        return _form(client, redirect_uri, audience, params, f"{user['username']} does not have the {audience} role. Ask an admin.", username)
    code = store.create_code(client["client_id"], user["username"], redirect_uri, params["code_challenge"], audience)
    return _redirect(redirect_uri, code=code, state=state, iss=_base(request))


# --- tokens ----------------------------------------------------------------------------------

def _error(error: str, description: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": error, "error_description": description}, status_code=status, headers={"Cache-Control": "no-store"})


def _issue(username: str, audience: str, client_id: str) -> JSONResponse:
    access_seconds = _seconds("ACCESS_TOKEN_MINUTES", 60, 60)
    access, _ = store.issue_token("access", username, [audience], access_seconds, client_id=client_id)
    refresh, _ = store.issue_token("refresh", username, [audience], _seconds("REFRESH_TOKEN_DAYS", 30, 86400), client_id=client_id)
    return JSONResponse(
        {"access_token": access, "token_type": "Bearer", "expires_in": access_seconds, "refresh_token": refresh, "scope": audience},
        headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
    )


def _challenge_of(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


@router.post("/oauth/token")
async def token(request: Request):
    _require_enabled()
    form = {key: str(value) for key, value in (await request.form()).items()}
    grant = form.get("grant_type", "")
    client_id = form.get("client_id", "")
    if store.get_client(client_id) is None:
        return _error("invalid_client", "Unknown client_id.", 401)
    if grant == "authorization_code":
        record = store.take_code(form.get("code", ""))
        if record is None or record["client_id"] != client_id or record["redirect_uri"] != form.get("redirect_uri", record["redirect_uri"]):
            return _error("invalid_grant", "The code is unknown, used, expired, or for another client.")
        verifier = form.get("code_verifier", "")
        if not _VERIFIER.match(verifier) or _challenge_of(verifier) != record["challenge"]:
            return _error("invalid_grant", "The PKCE code_verifier does not match.")
        audience = record["audience"]
        username = record["username"]
    elif grant == "refresh_token":
        row = store.find_token(form.get("refresh_token", ""), ("refresh",))
        if row is None or row["client_id"] != client_id:
            return _error("invalid_grant", "The refresh token is unknown, expired, revoked, or for another client.")
        store.revoke_by_value(form["refresh_token"])
        audience, username = row["audience"], row["username"]
    else:
        return _error("unsupported_grant_type", "Use authorization_code or refresh_token.")
    if form.get("resource"):
        try:
            if audience_for(form["resource"], "") != audience:
                return _error("invalid_target", "The resource does not match the one that was authorized.")
        except BadRequest as exc:
            return _error("invalid_target", str(exc))
    user = store.get_user(username)
    if user is None or user["disabled"] or audience not in user["roles"].split(","):
        return _error("invalid_grant", f"The user can no longer use {audience}.")
    return _issue(username, audience, client_id)


@router.post("/oauth/revoke")
async def revoke(request: Request):
    _require_enabled()
    form = await request.form()
    value = str(form.get("token") or "")
    if value:
        store.revoke_by_value(value)
    return JSONResponse({}, headers={"Cache-Control": "no-store"})
