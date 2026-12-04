"""Sign-in, users and personal tokens under /api/auth."""

import threading
import time

from fastapi import APIRouter, HTTPException, Request, Response

from backend import security
from backend.errors import BadRequest, NotFound
from backend.security import store
from backend.security.middleware import SESSION_COOKIE, cookies_of, headers_of, is_https

router = APIRouter()


class _Limiter:
    """Failed sign-ins per key in a sliding window."""

    def __init__(self, limit: int, window: int):
        self.limit, self.window = limit, window
        self.failures: dict[str, list[float]] = {}
        self.lock = threading.Lock()

    def blocked(self, key: str) -> bool:
        with self.lock:
            recent = [t for t in self.failures.get(key, []) if time.monotonic() - t < self.window]
            self.failures[key] = recent
            return len(recent) >= self.limit

    def fail(self, key: str) -> None:
        with self.lock:
            self.failures.setdefault(key, []).append(time.monotonic())

    def clear(self, key: str) -> None:
        with self.lock:
            self.failures.pop(key, None)


_by_user = _Limiter(10, 900)
_by_address = _Limiter(50, 900)


def check_credentials(username: str, password: str, address: str) -> dict:
    """The user for a name and password, with lockout after repeated failures."""
    keys = (f"user:{username.strip().lower()}", f"ip:{address}")
    if _by_user.blocked(keys[0]) or _by_address.blocked(keys[1]):
        raise BadRequest("Too many failed sign-ins. Wait 15 minutes and try again.")
    security.bootstrap()
    if not store.count_users():
        raise BadRequest("There are no users yet and the first admin could not be created. See the application log for the reason.")
    user = store.authenticate(username, password)
    if user is None:
        _by_user.fail(keys[0])
        _by_address.fail(keys[1])
        raise BadRequest("The user name or password is wrong, or the account is disabled.")
    _by_user.clear(keys[0])
    return user


def client_address(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    return forwarded or (request.client.host if request.client else "")


def _call(func):
    try:
        return func()
    except BadRequest as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except NotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


def _principal() -> security.Principal:
    principal = security.current()
    if principal is None or not principal.username:
        raise HTTPException(status_code=400, detail="Sign-in is turned off, so there are no users or tokens.")
    return principal


def _session_reply(user: dict, csrf: str, method: str) -> dict:
    return {"auth": True, "user": {**store.public_user(user), "method": method}, "csrf": csrf}


def _set_cookie(request: Request, response: Response, session_id: str) -> None:
    response.set_cookie(
        SESSION_COOKIE, session_id, max_age=security.session_hours() * 3600, httponly=True, samesite="lax", path="/",
        secure=is_https(headers_of(request.scope), request.url.scheme),
    )


@router.get("/api/auth/session")
def session(request: Request, response: Response) -> dict:
    """Who is signed in. With a trusted proxy header set, a session is made for that user."""
    if not security.enabled():
        return {"auth": False, "user": {"username": "", "roles": list(store.ROLES), "method": "none"}, "csrf": ""}
    current = store.get_session(cookies_of(headers_of(request.scope)).get(SESSION_COOKIE, ""))
    if current is not None:
        return _session_reply(store.get_user(current["username"]), current["csrf"], current["method"])
    header = security.env("TRUSTED_USER_HEADER")
    name = request.headers.get(header, "").strip() if header else ""
    if name:
        user = store.get_user(name)
        if user is None:
            roles = security.env("TRUSTED_USER_ROLES", "ux") or "ux"
            store.create_user(name, None, roles)
            user = store.get_user(name)
        if not user["disabled"] and "ux" in user["roles"].split(","):
            session_id, csrf = store.create_session(user["username"], "header", security.session_hours())
            _set_cookie(request, response, session_id)
            return _session_reply(user, csrf, "header")
    return {"auth": True, "user": None, "csrf": "", "password_sign_in": True}


@router.post("/api/auth/login")
def login(payload: dict, request: Request, response: Response) -> dict:
    if not security.enabled():
        raise HTTPException(status_code=400, detail="Sign-in is turned off.")
    user = _call(lambda: check_credentials(str(payload.get("username") or ""), str(payload.get("password") or ""), client_address(request)))
    if "ux" not in user["roles"].split(","):
        raise HTTPException(status_code=403, detail="This account is not allowed to use the web app.")
    session_id, csrf = store.create_session(user["username"], "password", security.session_hours())
    _set_cookie(request, response, session_id)
    return _session_reply(user, csrf, "password")


@router.post("/api/auth/logout", status_code=204)
def logout(request: Request, response: Response) -> None:
    session_id = cookies_of(headers_of(request.scope)).get(SESSION_COOKIE, "")
    if session_id:
        store.delete_session(session_id)
    response.delete_cookie(SESSION_COOKIE, path="/")


@router.post("/api/auth/password")
def change_password(payload: dict, request: Request) -> dict:
    principal = _principal()
    _call(lambda: check_credentials(principal.username, str(payload.get("current") or ""), client_address(request)))
    return _call(lambda: store.update_user(principal.username, {"password": str(payload.get("new") or "")}))


# --- users (admin) ---------------------------------------------------------------------------

@router.get("/api/auth/users")
def list_users() -> dict:
    return {"users": store.list_users(), "roles": list(store.ROLES)}


@router.post("/api/auth/users", status_code=201)
def create_user(payload: dict) -> dict:
    password = str(payload.get("password") or "") or None
    return _call(lambda: store.create_user(str(payload.get("username") or ""), password, payload.get("roles") or []))


def _admins_left_without(username: str) -> int:
    return sum(1 for user in store.list_users() if "admin" in user["roles"] and not user["disabled"] and user["username"] != username)


@router.patch("/api/auth/users/{username}")
def update_user(username: str, payload: dict) -> dict:
    principal = _principal()
    losing_admin = ("roles" in payload and "admin" not in (payload.get("roles") or [])) or bool(payload.get("disabled"))
    if losing_admin and username == principal.username:
        raise HTTPException(status_code=400, detail="You cannot remove your own admin role or disable yourself.")
    if losing_admin and not _admins_left_without(username):
        raise HTTPException(status_code=400, detail="Keep at least one active admin.")
    return _call(lambda: store.update_user(username, payload))


@router.delete("/api/auth/users/{username}", status_code=204)
def delete_user(username: str) -> None:
    if username == _principal().username:
        raise HTTPException(status_code=400, detail="You cannot delete yourself.")
    if not _admins_left_without(username):
        raise HTTPException(status_code=400, detail="Keep at least one active admin.")
    _call(lambda: store.delete_user(username))


# --- personal tokens -------------------------------------------------------------------------

@router.get("/api/auth/tokens")
def list_tokens(all: bool = False) -> dict:
    principal = _principal()
    return {"tokens": store.list_tokens(None if all and principal.is_admin else principal.username)}


@router.post("/api/auth/tokens", status_code=201)
def create_token(payload: dict) -> dict:
    """A token for the REST API, MCP, or both, acting as the caller or, for an admin, as `username`. It is shown once."""
    principal = _principal()
    owner = str(payload.get("username") or "").strip() or principal.username
    if owner != principal.username and not principal.is_admin:
        raise HTTPException(status_code=403, detail="Only an admin can make tokens for another user.")
    user = store.get_user(owner)
    if user is None or user["disabled"]:
        raise HTTPException(status_code=404, detail="No such active user.")
    roles = set(user["roles"].split(","))
    audience = payload.get("audience") or ["mcp"]
    audience = [audience] if isinstance(audience, str) else list(audience)
    missing = [item for item in audience if item not in roles]
    if missing:
        raise HTTPException(status_code=403, detail=f"{owner} does not have the {missing[0]} role, so cannot have a token for it.")
    try:
        days = max(1, min(int(payload.get("days") or 90), 365))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="days must be a whole number from 1 to 365.") from None
    name = str(payload.get("name") or "").strip() or "Personal token"
    token, record = _call(lambda: store.issue_token("pat", owner, audience, days * 86400, name))
    return {"token": token, **record}


@router.delete("/api/auth/tokens/{token_id}", status_code=204)
def revoke_token(token_id: str) -> None:
    principal = _principal()
    row = store.get_token_by_id(token_id)
    if row is None or (row["username"] != principal.username and not principal.is_admin):
        raise HTTPException(status_code=404, detail="No such token.")
    store.revoke_token(token_id)
