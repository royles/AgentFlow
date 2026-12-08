"""SQLite storage for flows, runs, steps, conversations, schedules and MCP servers.

One file, `agentflow.db` in the data directory. Each call opens a short-lived
connection; WAL mode lets the executor threads write while the API reads.
"""

import json
import os
import secrets
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

from backend.settings import data_dir

_lock = threading.Lock()
_ready: set[str] = set()

SCHEMA = """
CREATE TABLE IF NOT EXISTS flows (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    goal TEXT NOT NULL DEFAULT '',
    spec TEXT NOT NULL,
    owner TEXT NOT NULL DEFAULT '',
    visibility TEXT NOT NULL DEFAULT 'private',
    version INTEGER NOT NULL DEFAULT 1,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    flow_id TEXT NOT NULL,
    username TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS conversations_flow ON conversations(flow_id, username);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    flow_id TEXT NOT NULL,
    flow_name TEXT NOT NULL DEFAULT '',
    flow_version INTEGER NOT NULL DEFAULT 1,
    spec TEXT NOT NULL,
    input TEXT NOT NULL DEFAULT '',
    output TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    error TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'api',
    username TEXT NOT NULL DEFAULT '',
    conversation_id TEXT NOT NULL DEFAULT '',
    schedule_id TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL,
    started_at INTEGER,
    finished_at INTEGER,
    tokens_in INTEGER NOT NULL DEFAULT 0,
    tokens_out INTEGER NOT NULL DEFAULT 0,
    judgement TEXT NOT NULL DEFAULT '',
    rating TEXT NOT NULL DEFAULT '',
    rating_comment TEXT NOT NULL DEFAULT '',
    outcome TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS runs_flow ON runs(flow_id, created_at);
CREATE INDEX IF NOT EXISTS runs_conversation ON runs(conversation_id, created_at);
CREATE INDEX IF NOT EXISTS runs_user ON runs(username, created_at);
CREATE TABLE IF NOT EXISTS media (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    step_id TEXT NOT NULL DEFAULT '',
    mime TEXT NOT NULL,
    data BLOB NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS media_run ON media(run_id);
CREATE TABLE IF NOT EXISTS steps (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    node_id TEXT NOT NULL,
    parent_id TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'agent',
    attempt INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL,
    input TEXT NOT NULL DEFAULT '',
    output TEXT NOT NULL DEFAULT '',
    tool_calls TEXT NOT NULL DEFAULT '[]',
    route TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    started_at INTEGER,
    finished_at INTEGER,
    tokens_in INTEGER NOT NULL DEFAULT 0,
    tokens_out INTEGER NOT NULL DEFAULT 0,
    judgement TEXT NOT NULL DEFAULT '',
    thoughts TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS steps_run ON steps(run_id, started_at);
CREATE TABLE IF NOT EXISTS questions (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    root_run_id TEXT NOT NULL,
    step_id TEXT NOT NULL DEFAULT '',
    flow_id TEXT NOT NULL DEFAULT '',
    flow_name TEXT NOT NULL DEFAULT '',
    node_id TEXT NOT NULL DEFAULT '',
    agent TEXT NOT NULL DEFAULT '',
    question TEXT NOT NULL,
    choices TEXT NOT NULL DEFAULT '[]',
    assumptions TEXT NOT NULL DEFAULT '[]',
    multiple INTEGER NOT NULL DEFAULT 0,
    allow_other INTEGER NOT NULL DEFAULT 1,
    username TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    answer TEXT NOT NULL DEFAULT '',
    answered_by TEXT NOT NULL DEFAULT '',
    answered_via TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    answered_at INTEGER
);
CREATE INDEX IF NOT EXISTS questions_user ON questions(username, status, created_at);
CREATE INDEX IF NOT EXISTS questions_run ON questions(root_run_id, status);
CREATE TABLE IF NOT EXISTS schedules (
    id TEXT PRIMARY KEY,
    flow_id TEXT NOT NULL,
    owner TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL DEFAULT '',
    cron TEXT NOT NULL,
    timezone TEXT NOT NULL DEFAULT 'UTC',
    input TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at INTEGER NOT NULL,
    next_run_at INTEGER,
    last_run_at INTEGER,
    last_run_id TEXT NOT NULL DEFAULT '',
    last_status TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS mcp_servers (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    url TEXT NOT NULL,
    headers TEXT NOT NULL DEFAULT '{}',
    enabled INTEGER NOT NULL DEFAULT 1,
    owner TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY,
    group_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    root_run_id TEXT NOT NULL,
    step_id TEXT NOT NULL DEFAULT '',
    flow_id TEXT NOT NULL DEFAULT '',
    flow_name TEXT NOT NULL DEFAULT '',
    node_id TEXT NOT NULL DEFAULT '',
    agent TEXT NOT NULL DEFAULT '',
    tool_ref TEXT NOT NULL,
    tool_name TEXT NOT NULL DEFAULT '',
    arguments TEXT NOT NULL DEFAULT '{}',
    summary TEXT NOT NULL DEFAULT '',
    agent_note TEXT NOT NULL DEFAULT '',
    impact TEXT NOT NULL DEFAULT 'write',
    grant_scopes TEXT NOT NULL DEFAULT '[]',
    username TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    decision TEXT NOT NULL DEFAULT '',
    decided_by TEXT NOT NULL DEFAULT '',
    decided_via TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    edits TEXT NOT NULL DEFAULT '',
    grant_id TEXT NOT NULL DEFAULT '',
    revision INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    decided_at INTEGER
);
CREATE INDEX IF NOT EXISTS approvals_user ON approvals(username, status);
CREATE INDEX IF NOT EXISTS approvals_root ON approvals(root_run_id);
CREATE INDEX IF NOT EXISTS approvals_group ON approvals(group_id);
CREATE TABLE IF NOT EXISTS approval_grants (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    flow_id TEXT NOT NULL DEFAULT '',
    flow_name TEXT NOT NULL DEFAULT '',
    tool_ref TEXT NOT NULL,
    tool_name TEXT NOT NULL DEFAULT '',
    scope TEXT NOT NULL,
    arguments TEXT NOT NULL DEFAULT '{}',
    context TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    created_from TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    uses INTEGER NOT NULL DEFAULT 0,
    last_used_at INTEGER,
    revoked INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS grants_user ON approval_grants(username, tool_ref);
CREATE TABLE IF NOT EXISTS notify_prefs (
    username TEXT NOT NULL,
    channel TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 0,
    address TEXT NOT NULL DEFAULT '',
    verified_at INTEGER,
    options TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (username, channel)
);
CREATE TABLE IF NOT EXISTS notify_codes (
    username TEXT NOT NULL,
    channel TEXT NOT NULL,
    address TEXT NOT NULL,
    code_hash TEXT NOT NULL,
    expires_at INTEGER NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (username, channel)
);
CREATE TABLE IF NOT EXISTS notify_log (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    channel TEXT NOT NULL,
    kind TEXT NOT NULL,
    group_id TEXT NOT NULL DEFAULT '',
    ref TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS notify_log_group ON notify_log(group_id, channel, kind);
CREATE TABLE IF NOT EXISTS flow_versions (
    flow_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    goal TEXT NOT NULL DEFAULT '',
    spec TEXT NOT NULL,
    author TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    changes TEXT NOT NULL DEFAULT '[]',
    restored_from INTEGER,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (flow_id, version)
);
"""


def _add_missing_columns(conn: sqlite3.Connection) -> None:
    """Databases made by earlier versions lack columns added since; there is no migration framework."""
    for table, column, definition in (("runs", "outcome", "TEXT NOT NULL DEFAULT ''"), ("steps", "thoughts", "TEXT NOT NULL DEFAULT '{}'")):
        have = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if column not in have:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


@contextmanager
def connection() -> Iterator[sqlite3.Connection]:
    database = data_dir() / "agentflow.db"
    key = str(database)
    missing = not database.exists()
    conn = sqlite3.connect(database, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    if key not in _ready or missing:
        with _lock:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(SCHEMA)
            _add_missing_columns(conn)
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


def now_ms() -> int:
    return int(time.time() * 1000)


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(6)}"


def loads(value: str, default):
    if not value:
        return default
    try:
        return json.loads(value)
    except ValueError:
        return default


def json_field(column: str, path: str) -> str:
    """SQL for a field of a JSON column that is NULL when the column is empty or not JSON. A bare json_extract fails the whole query on
    the first such row, and unjudged runs and steps keep an empty judgement."""
    return f"CASE WHEN json_valid({column}) THEN json_extract({column}, '{path}') END"


def dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False)
