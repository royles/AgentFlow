"""Users, sessions, tokens and OAuth clients, in `security.db` in the data directory.

Passwords are hashed with scrypt. Session ids, tokens and authorization codes are
random and only their SHA-256 hashes are stored, so a copy of the database does
not let anyone sign in.
"""

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

from backend.errors import BadRequest, NotFound
from backend.security.config import TOKEN_PREFIX
from backend.settings import data_dir

ROLES = ("admin", "ux", "api", "mcp")
AUDIENCES = ("api", "mcp")
USERNAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]{0,63}$")
MIN_PASSWORD = 10

_lock = threading.Lock()
_ready: set[str] = set()


@contextmanager
def connection() -> Iterator[sqlite3.Connection]:
    database = data_dir() / "security.db"
    key = str(database)
    missing = not database.exists()
    conn = sqlite3.connect(database, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    if key not in _ready or missing:
        with _lock:
            _init(conn)
            _ready.add(key)
        try:
            os.chmod(database, 0o600)
        except OSError:
            pass
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _init(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            username TEXT PRIMARY KEY,
            password_hash TEXT NOT NULL DEFAULT '',
            roles TEXT NOT NULL DEFAULT '',
            disabled INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL,
            last_login_at INTEGER
        );
        CREATE TABLE IF NOT EXISTS sessions (
            id_hash TEXT PRIMARY KEY,
            username TEXT NOT NULL REFERENCES users(username) ON DELETE CASCADE,
            csrf TEXT NOT NULL,
            method TEXT NOT NULL,
            created_at INTEGER NOT NULL,
            expires_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS tokens (
            id TEXT PRIMARY KEY,
            hash TEXT NOT NULL UNIQUE,
            kind TEXT NOT NULL,
            username TEXT NOT NULL REFERENCES users(username) ON DELETE CASCADE,
            name TEXT NOT NULL DEFAULT '',
            audience TEXT NOT NULL,
            client_id TEXT NOT NULL DEFAULT '',
            created_at INTEGER NOT NULL,
            expires_at INTEGER NOT NULL,
            last_used_at INTEGER,
            revoked INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS tokens_user ON tokens(username);
        CREATE TABLE IF NOT EXISTS oauth_clients (
            client_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            redirect_uris TEXT NOT NULL,
            created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS oauth_codes (
            hash TEXT PRIMARY KEY,
            client_id TEXT NOT NULL,
            username TEXT NOT NULL,
            redirect_uri TEXT NOT NULL,
            challenge TEXT NOT NULL,
            audience TEXT NOT NULL,
            expires_at INTEGER NOT NULL
        );
        """
    )


def now() -> int:
    return int(time.time())


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


# --- passwords -------------------------------------------------------------------------------

_N, _R, _P = 2**14, 8, 1


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    key = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    return f"scrypt${_N}${_R}${_P}${base64.b64encode(salt).decode()}${base64.b64encode(key).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt, key = stored.split("$")
        if scheme != "scrypt":
            return False
        actual = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p), dklen=32)
        return hmac.compare_digest(actual, base64.b64decode(key))
    except (ValueError, TypeError):
        return False


_DUMMY = hash_password(secrets.token_hex(8))


def check_password_rules(password: str) -> None:
    if len(password) < MIN_PASSWORD:
        raise BadRequest(f"Passwords must be at least {MIN_PASSWORD} characters.")
    if len(password) > 256:
        raise BadRequest("Passwords must be 256 characters or fewer.")


# --- users -----------------------------------------------------------------------------------

def _roles(value) -> list[str]:
    items = value.split(",") if isinstance(value, str) else list(value or [])
    roles = sorted({str(item).strip().lower() for item in items if str(item).strip()})
    unknown = [role for role in roles if role not in ROLES]
    if unknown:
        raise BadRequest(f"Unknown role {unknown[0]!r}. Roles are: {', '.join(ROLES)}.")
    return roles


def public_user(row: sqlite3.Row | dict) -> dict:
    return {
        "username": row["username"], "roles": [r for r in row["roles"].split(",") if r], "disabled": bool(row["disabled"]),
        "created_at": row["created_at"], "last_login_at": row["last_login_at"], "has_password": bool(row["password_hash"]),
    }


def get_user(username: str) -> dict | None:
    with connection() as conn:
        row = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    return dict(row) if row else None


def list_users() -> list[dict]:
    with connection() as conn:
        return [public_user(row) for row in conn.execute("SELECT * FROM users ORDER BY username")]


def count_users() -> int:
    with connection() as conn:
        return conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]


def create_user(username: str, password: str | None, roles, check_rules: bool = True) -> dict:
    username = str(username or "").strip()
    if not USERNAME.match(username):
        raise BadRequest("User names are 1 to 64 letters, digits, dots, dashes, underscores or @, starting with a letter or digit.")
    if password is not None and check_rules:
        check_password_rules(password)
    roles = _roles(roles)
    with connection() as conn:
        if conn.execute("SELECT 1 FROM users WHERE username = ? COLLATE NOCASE", (username,)).fetchone():
            raise BadRequest(f"There is already a user called {username}.")
        conn.execute(
            "INSERT INTO users (username, password_hash, roles, created_at) VALUES (?, ?, ?, ?)",
            (username, hash_password(password) if password else "", ",".join(roles), now()),
        )
    return public_user(get_user(username))


def update_user(username: str, changes: dict) -> dict:
    user = get_user(username)
    if user is None:
        raise NotFound("No such user.")
    fields: dict = {}
    if "roles" in changes:
        fields["roles"] = ",".join(_roles(changes["roles"]))
    if "disabled" in changes:
        fields["disabled"] = 1 if changes["disabled"] else 0
    if changes.get("password"):
        check_password_rules(str(changes["password"]))
        fields["password_hash"] = hash_password(str(changes["password"]))
    if not fields:
        return public_user(user)
    with connection() as conn:
        conn.execute(f"UPDATE users SET {', '.join(f'{k} = ?' for k in fields)} WHERE username = ?", (*fields.values(), username))
        if "password_hash" in fields or fields.get("disabled") or "roles" in fields:
            # A changed password, role or a disabled account ends existing sign-ins.
            conn.execute("DELETE FROM sessions WHERE username = ?", (username,))
        if "password_hash" in fields or fields.get("disabled"):
            conn.execute("UPDATE tokens SET revoked = 1 WHERE username = ? AND kind != 'pat'", (username,))
        if fields.get("disabled"):
            conn.execute("UPDATE tokens SET revoked = 1 WHERE username = ?", (username,))
    return public_user(get_user(username))


def delete_user(username: str) -> None:
    with connection() as conn:
        if not conn.execute("DELETE FROM users WHERE username = ?", (username,)).rowcount:
            raise NotFound("No such user.")


def authenticate(username: str, password: str) -> dict | None:
    user = get_user(str(username or "").strip())
    if user is None or not user["password_hash"]:
        verify_password(password, _DUMMY)  # same work either way, so timing does not reveal user names
        return None
    if not verify_password(password, user["password_hash"]) or user["disabled"]:
        return None
    with connection() as conn:
        conn.execute("UPDATE users SET last_login_at = ? WHERE username = ?", (now(), user["username"]))
    return user


# --- sessions --------------------------------------------------------------------------------

def create_session(username: str, method: str, hours: int) -> tuple[str, str]:
    session_id, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
    with connection() as conn:
        conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now(),))
        conn.execute(
            "INSERT INTO sessions (id_hash, username, csrf, method, created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?)",
            (digest(session_id), username, csrf, method, now(), now() + hours * 3600),
        )
    return session_id, csrf


def get_session(session_id: str) -> dict | None:
    if not session_id:
        return None
    with connection() as conn:
        row = conn.execute(
            "SELECT s.*, u.roles, u.disabled FROM sessions s JOIN users u ON u.username = s.username WHERE s.id_hash = ?",
            (digest(session_id),),
        ).fetchone()
    if row is None or row["expires_at"] < now() or row["disabled"]:
        return None
    return dict(row)


def delete_session(session_id: str) -> None:
    with connection() as conn:
        conn.execute("DELETE FROM sessions WHERE id_hash = ?", (digest(session_id),))


# --- tokens ----------------------------------------------------------------------------------

def _audience(value) -> list[str]:
    items = value.split(",") if isinstance(value, str) else list(value or [])
    audience = sorted({str(item).strip().lower() for item in items if str(item).strip()})
    if not audience or any(item not in AUDIENCES for item in audience):
        raise BadRequest("A token is for api, mcp, or both.")
    return audience


def issue_token(kind: str, username: str, audience, seconds: int, name: str = "", client_id: str = "") -> tuple[str, dict]:
    """Returns (the token, its public record). The token itself is never stored."""
    label = {"pat": "pat", "access": "at", "refresh": "rt"}[kind]
    token = f"{TOKEN_PREFIX}_{label}_{secrets.token_urlsafe(32)}"
    token_id = secrets.token_hex(6)
    audience = _audience(audience)
    with connection() as conn:
        conn.execute("DELETE FROM tokens WHERE expires_at < ? AND kind != 'pat'", (now() - 86400,))
        conn.execute(
            "INSERT INTO tokens (id, hash, kind, username, name, audience, client_id, created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (token_id, digest(token), kind, username, name[:80], ",".join(audience), client_id, now(), now() + seconds),
        )
    return token, public_token(get_token_by_id(token_id))


def get_token_by_id(token_id: str) -> dict | None:
    with connection() as conn:
        row = conn.execute(
            "SELECT t.*, c.name AS client_name FROM tokens t LEFT JOIN oauth_clients c ON c.client_id = t.client_id WHERE t.id = ?",
            (token_id,),
        ).fetchone()
    return dict(row) if row else None


def find_token(token: str, kinds: tuple[str, ...]) -> dict | None:
    """A live token of one of `kinds`, joined with its user's roles. None when unknown, expired or revoked."""
    with connection() as conn:
        row = conn.execute(
            "SELECT t.*, u.roles, u.disabled FROM tokens t JOIN users u ON u.username = t.username WHERE t.hash = ?",
            (digest(token),),
        ).fetchone()
        if row is None or row["kind"] not in kinds or row["revoked"] or row["disabled"] or row["expires_at"] < now():
            return None
        if not row["last_used_at"] or now() - row["last_used_at"] > 60:
            conn.execute("UPDATE tokens SET last_used_at = ? WHERE id = ?", (now(), row["id"]))
    return dict(row)


def public_token(row: dict) -> dict:
    return {
        "id": row["id"], "kind": row["kind"], "username": row["username"], "name": row["name"],
        "audience": row["audience"].split(","), "client_id": row["client_id"], "client_name": row.get("client_name") or "",
        "created_at": row["created_at"], "expires_at": row["expires_at"], "last_used_at": row["last_used_at"],
        "revoked": bool(row["revoked"]),
    }


def list_tokens(username: str | None) -> list[dict]:
    """Personal tokens and live OAuth access tokens; refresh tokens are not listed."""
    where, params = "t.kind != 'refresh' AND t.revoked = 0 AND t.expires_at > ?", [now()]
    if username is not None:
        where += " AND t.username = ?"
        params.append(username)
    with connection() as conn:
        rows = conn.execute(
            f"SELECT t.*, c.name AS client_name FROM tokens t LEFT JOIN oauth_clients c ON c.client_id = t.client_id "
            f"WHERE {where} ORDER BY t.created_at DESC LIMIT 500",
            tuple(params),
        ).fetchall()
    return [public_token(dict(row)) for row in rows]


def revoke_token(token_id: str) -> None:
    """Revoke a token. Revoking an OAuth access token also revokes the client's refresh tokens for that user."""
    row = get_token_by_id(token_id)
    if row is None:
        raise NotFound("No such token.")
    with connection() as conn:
        conn.execute("UPDATE tokens SET revoked = 1 WHERE id = ?", (token_id,))
        if row["client_id"]:
            conn.execute(
                "UPDATE tokens SET revoked = 1 WHERE username = ? AND client_id = ? AND kind = 'refresh'",
                (row["username"], row["client_id"]),
            )


def revoke_by_value(token: str) -> None:
    with connection() as conn:
        conn.execute("UPDATE tokens SET revoked = 1 WHERE hash = ?", (digest(token),))


# --- OAuth clients and codes -----------------------------------------------------------------

def register_client(name: str, redirect_uris: list[str]) -> dict:
    client_id = f"{TOKEN_PREFIX}_client_{secrets.token_urlsafe(16)}"
    with connection() as conn:
        if conn.execute("SELECT COUNT(*) FROM oauth_clients").fetchone()[0] >= 5000:
            # Clients nobody ever signed in with are dropped first, so junk registrations cannot lock real ones out.
            conn.execute(
                "DELETE FROM oauth_clients WHERE created_at < ? AND client_id NOT IN (SELECT client_id FROM tokens WHERE client_id != '') "
                "AND client_id NOT IN (SELECT client_id FROM oauth_codes)", (now() - 86400,))
            if conn.execute("SELECT COUNT(*) FROM oauth_clients").fetchone()[0] >= 5000:
                raise BadRequest("Too many registered clients.")
        conn.execute(
            "INSERT INTO oauth_clients (client_id, name, redirect_uris, created_at) VALUES (?, ?, ?, ?)",
            (client_id, name, json.dumps(redirect_uris), now()),
        )
    return get_client(client_id)


def get_client(client_id: str) -> dict | None:
    with connection() as conn:
        row = conn.execute("SELECT * FROM oauth_clients WHERE client_id = ?", (client_id,)).fetchone()
    if row is None:
        return None
    return {**dict(row), "redirect_uris": json.loads(row["redirect_uris"])}


def create_code(client_id: str, username: str, redirect_uri: str, challenge: str, audience: str) -> str:
    code = secrets.token_urlsafe(32)
    with connection() as conn:
        conn.execute("DELETE FROM oauth_codes WHERE expires_at < ?", (now(),))
        conn.execute(
            "INSERT INTO oauth_codes (hash, client_id, username, redirect_uri, challenge, audience, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (digest(code), client_id, username, redirect_uri, challenge, audience, now() + 300),
        )
    return code


def take_code(code: str) -> dict | None:
    """The code's record, removed so it can only be used once."""
    with connection() as conn:
        row = conn.execute("SELECT * FROM oauth_codes WHERE hash = ?", (digest(code),)).fetchone()
        if row is None:
            return None
        conn.execute("DELETE FROM oauth_codes WHERE hash = ?", (digest(code),))
    return dict(row) if row["expires_at"] >= now() else None
