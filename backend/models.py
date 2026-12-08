"""Call the configured agent model or judge model, whichever provider hosts it.

Messages use one provider-neutral shape, converted by each provider module:

- {"role": "user", "content": str}
- {"role": "assistant", "content": str, "tool_calls": [{"id", "name", "arguments": dict}], "reasoning_blocks": [...]}
  (`reasoning_blocks` are the provider's own thinking blocks from that turn, sent back unchanged when the model asked for tools)
- {"role": "tool", "tool_call_id": str, "name": str, "content": str, "is_error": bool}

Tools are {"name", "description", "parameters": JSON Schema}.
"""

import contextvars
import json
import threading

from backend import bedrock, model_settings, openai_compat
from backend.errors import BadRequest
from backend.settings import model_concurrency

# Set by a caller that may stop waiting for this call, such as a run being stopped; a call still queued for the model then gives up.
abandoned: contextvars.ContextVar[threading.Event | None] = contextvars.ContextVar("model_call_abandoned", default=None)

# Set by a caller that shows what the call is doing: called with {"queued"}, {"tokens", "thinking", "first_token_s"} or {"retry", ...}.
progress: contextvars.ContextVar = contextvars.ContextVar("model_call_progress", default=None)

_gates: dict[tuple, threading.BoundedSemaphore] = {}
_gates_lock = threading.Lock()
_in_use: dict[tuple, int] = {}


class Abandoned(Exception):
    """The caller stopped waiting before a turn with the model became free."""


def _endpoint(cfg: dict, role: str, provider: str, model: str) -> tuple:
    """Providers set their quotas per model and account, so calls are counted per model at each endpoint."""
    if provider == "bedrock":
        return provider, model_settings.effective_region(cfg, role), model
    return provider, model_settings.openai_base_url(cfg, role) or openai_compat.DEFAULT_BASE_URL, model


def _gate(key: tuple) -> threading.BoundedSemaphore | None:
    limit = model_concurrency()
    if not limit:
        return None
    with _gates_lock:
        if key not in _gates:
            _gates[key] = threading.BoundedSemaphore(limit)
        return _gates[key]


def _acquire(gate: threading.BoundedSemaphore, key: tuple) -> None:
    stop, report = abandoned.get(), progress.get()
    if not gate.acquire(blocking=False):
        if report is not None:
            report({"queued": True, "limit": model_concurrency()})
        while not gate.acquire(timeout=0.2):
            if stop is not None and stop.is_set():
                raise Abandoned("The caller stopped waiting for a turn with the model.")
    with _gates_lock:
        _in_use[key] = _in_use.get(key, 0) + 1


def _release(gate: threading.BoundedSemaphore, key: tuple) -> None:
    with _gates_lock:
        _in_use[key] = max(0, _in_use.get(key, 0) - 1)
    gate.release()


def usage() -> list[dict]:
    """Model calls in flight per endpoint, against the limit."""
    with _gates_lock:
        return [{"provider": key[0], "endpoint": key[1], "model": key[2], "in_flight": _in_use.get(key, 0), "limit": model_concurrency()} for key in _gates]


def resolve(cfg: dict, role: str) -> str:
    """The judge can be set to reuse the agent model; every other role is itself."""
    return "llm" if role == "judge" and cfg["judge"]["provider"] == "same" else role


def configured(cfg: dict, role: str = "llm") -> bool:
    return cfg[resolve(cfg, role)]["provider"] not in ("none", "same")


def model_name(cfg: dict, role: str = "llm", override: str = "") -> str:
    return override or cfg[resolve(cfg, role)]["model"]


def chat(cfg: dict, system: str, messages: list[dict], tools: list[dict] | None = None, role: str = "llm",
         model: str = "", options: dict | None = None) -> dict:
    """One model turn: {"text", "tool_calls", "usage", "thinking", "reasoning_blocks"}. `model` overrides the configured model id."""
    role = resolve(cfg, role)
    section = cfg[role]
    chosen = model or section["model"]
    if section["provider"] in ("bedrock", "openai"):
        key = _endpoint(cfg, role, section["provider"], chosen)
        gate = _gate(key)
        if gate is not None:
            _acquire(gate, key)
        calling = {**(options or {}), "progress": progress.get(), "stop": abandoned.get()}
        try:
            if section["provider"] == "bedrock":
                return bedrock.chat(model_settings.bedrock_credentials(cfg, role), chosen, system, messages, tools or [], options or {})
            return openai_compat.chat(model_settings.openai_credentials(cfg, role), chosen, system, messages, tools or [], calling)
        finally:
            if gate is not None:
                _release(gate, key)
    raise BadRequest("No agent model is configured. Set one on the Models page." if role == "llm" else "No judge model is configured.")


# Tokens the model may spend thinking, by effort. Bedrock takes a budget; OpenAI-style servers take the effort word.
THINKING_BUDGETS = {"low": 2048, "medium": 6000, "high": 16000}


def thinking_options(thinking: dict) -> dict:
    """The provider-neutral request for extended thinking, from an agent's `thinking` setting."""
    effort = thinking.get("effort") if thinking.get("effort") in THINKING_BUDGETS else "medium"
    return {"effort": effort, "budget_tokens": THINKING_BUDGETS[effort]}


def generate(cfg: dict, prompt: str, role: str = "llm", system: str = "") -> str:
    return ask(cfg, prompt, role, system)[0]


def ask(cfg: dict, prompt: str, role: str = "llm", system: str = "") -> tuple[str, dict]:
    """One prompt, one answer, and the tokens it took: {"input", "output"}."""
    reply = chat(cfg, system, [{"role": "user", "content": prompt}], role=role, options={"temperature": 0})
    if not reply["text"]:
        raise BadRequest("The model returned an empty reply.")
    usage = reply.get("usage") or {}
    return reply["text"], {"input": int(usage.get("input") or 0), "output": int(usage.get("output") or 0)}


def parse_json(text: str, kind: str = "object"):
    """The first JSON object (or array) in a model reply, which may wrap it in prose or a code fence."""
    open_, close = ("{", "}") if kind == "object" else ("[", "]")
    start, end = text.find(open_), text.rfind(close)
    if start < 0 or end <= start:
        raise BadRequest("The model did not reply with JSON.")
    try:
        data = json.loads(text[start : end + 1])
    except ValueError:
        raise BadRequest("The model's reply was not valid JSON.") from None
    if not isinstance(data, dict if kind == "object" else list):
        raise BadRequest(f"The model's reply was not a JSON {kind}.")
    return data
