"""Paths and environment for a Cloudera AI project."""

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PREFIX = "AGENTFLOW_"


def env(name: str, default: str = "") -> str:
    return os.environ.get(PREFIX + name, default).strip()


def env_int(name: str, default: int, low: int = 0, high: int = 1_000_000) -> int:
    try:
        return max(low, min(int(env(name, str(default))), high))
    except ValueError:
        return default


def env_flag(name: str, default: bool = False) -> bool:
    value = env(name, "on" if default else "off").lower()
    return value not in ("off", "0", "false", "no", "")


def data_dir() -> Path:
    """Directory for the SQLite databases and saved settings."""
    raw = env("DATA_DIR", "data") or "data"
    path = Path(raw)
    if not path.is_absolute():
        path = ROOT / path
    path.mkdir(parents=True, exist_ok=True)
    return path


def run_workers() -> int:
    """Flow runs that may execute at the same time."""
    return env_int("RUN_WORKERS", 16, 1, 512)


def model_concurrency() -> int:
    """Calls in flight at once to one model at one endpoint, shared by every run and the judge. 0 (the default) means no limit;
    set it to what the provider's quota allows, so many runs share it instead of failing on throttling."""
    return env_int("MODEL_CONCURRENCY", 0, 0, 10_000)


def model_timeout_seconds() -> int:
    """Longest wait for a model to send anything: its first token, or the next one while streaming. A long reply that keeps
    streaming is never cut off; the run's own time limit still applies."""
    return env_int("MODEL_TIMEOUT_SECONDS", 600, 10, 3600)


def model_retries() -> int:
    """Retries of a model call refused for being busy (HTTP 429, 5xx) or dropped on the way. A call that timed out is not
    retried: asking again would take as long."""
    return env_int("MODEL_RETRIES", 4, 0, 10)


def model_stream() -> bool:
    """Stream replies from OpenAI-compatible servers, so a long answer shows progress and is not cut off by a timeout."""
    return env_flag("MODEL_STREAM", True)


def openai_extra_body() -> dict:
    """Extra JSON fields for every OpenAI-compatible request (AGENTFLOW_OPENAI_EXTRA_BODY), for server options the API has no
    field for, such as {"chat_template_kwargs": {"enable_thinking": false}} to turn a vLLM or NIM model's reasoning off."""
    import json

    raw = env("OPENAI_EXTRA_BODY")
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def judge_workers() -> int:
    """Judgements made at once. Each run asks for several, so by default this keeps pace with the run workers."""
    return env_int("JUDGE_WORKERS", max(3, run_workers()), 1, 256)


def max_agent_steps() -> int:
    """Upper bound on model calls one agent may make in a single step (tool-calling turns)."""
    return env_int("MAX_AGENT_STEPS", 8, 1, 50)


def allow_private_urls() -> bool:
    """Whether the http_fetch tool may reach loopback and private networks. MCP servers are registered by admins and are not restricted."""
    return env_flag("ALLOW_PRIVATE_URLS", False)


def fetch_allowed_hosts() -> list[str]:
    """Hosts http_fetch may open even when the user did not give the address (AGENTFLOW_FETCH_ALLOW, comma separated; a leading dot allows subdomains)."""
    return [item.strip().lower() for item in env("FETCH_ALLOW").split(",") if item.strip()]


def prompt_cache() -> bool:
    """Ask Bedrock to cache the unchanging start of each agent's conversation. OpenAI-compatible servers cache by themselves."""
    return env_flag("PROMPT_CACHE", True)


def parallel_tools() -> int:
    """Tool calls from one model turn that run at the same time. 1 runs them one after another."""
    return env_int("PARALLEL_TOOLS", 4, 1, 16)


def tool_reuse_seconds() -> int:
    """How long, within one run, the result of a read-only tool call is reused for an identical call. 0 always calls again."""
    return env_int("TOOL_REUSE_SECONDS", 120, 0, 86_400)


def mcp_list_seconds() -> int:
    """How long an agent waits for one MCP server to list its tools before it starts work. Servers are asked together."""
    return env_int("MCP_LIST_SECONDS", 20, 5, 120)


def tool_result_chars() -> int:
    """Longest tool result passed to the model and kept in the trace. Results often hold the answer, so keep this generous."""
    return env_int("TOOL_RESULT_CHARS", 20_000, 2_000, 1_000_000)


def search_max_per_run() -> int:
    """Web searches one run may make. Each one is limited and billed by SerpApi."""
    return env_int("SEARCH_MAX_PER_RUN", 5, 1, 100)


def search_max_per_hour() -> int:
    """Web searches the whole app may make in an hour. 0 means no limit."""
    return env_int("SEARCH_MAX_PER_HOUR", 100, 0, 100_000)


def notify_listeners() -> bool:
    """Send notifications and read replies from email, Slack and SMS in the background."""
    return env_flag("NOTIFY_LISTENERS", True)


def scheduler_enabled() -> bool:
    return env_flag("SCHEDULER", True)


def mcp_allowed_hosts() -> list[str]:
    return [item.strip() for item in env("MCP_ALLOWED_HOSTS").split(",") if item.strip()]


def grant_anywhere() -> bool:
    """Whether a person may allow a tool in all of their flows, not just the flow it was asked in."""
    return env_flag("APPROVAL_GRANT_ANYWHERE", False)


def grant_max_days() -> int:
    """The longest a standing permission may last."""
    return env_int("APPROVAL_GRANT_MAX_DAYS", 90, 1, 3650)


def run_retention_days() -> int:
    """Days to keep runs, their steps and judgements. 0 keeps everything."""
    return env_int("RUN_RETENTION_DAYS", 0, 0, 36500)


def run_timeout_seconds() -> int:
    """Longest a run may spend working, not counting time spent waiting for a person. 0 means no limit."""
    return env_int("RUN_TIMEOUT_MINUTES", 30, 0, 24 * 60) * 60


def max_queued_runs() -> int:
    """Runs that may be waiting for a free worker across the whole app. 0 means no limit."""
    return env_int("MAX_QUEUED_RUNS", 100, 0, 100_000)


def max_active_runs_per_user() -> int:
    """Runs one user may have queued, running or waiting at once. 0 means no limit."""
    return env_int("MAX_ACTIVE_RUNS_PER_USER", 20, 0, 100_000)


def max_body_bytes() -> int:
    """Largest request body accepted, in bytes."""
    return env_int("MAX_BODY_MB", 10, 1, 1024) * 1024 * 1024


def http_threads() -> int:
    """Threads that serve requests. Most requests take milliseconds; some wait on a model or an MCP server."""
    return env_int("HTTP_THREADS", 200, 40, 2000)


def trusted_proxies() -> int:
    """How many reverse proxies sit in front of the app and append to X-Forwarded-For. 0 ignores that header."""
    return env_int("TRUSTED_PROXIES", 1, 0, 10)
