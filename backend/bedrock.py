"""Amazon Bedrock: chat with tool calling through the Converse API.

Saved keys are used when present. Otherwise boto3 falls back to its normal
chain: environment variables, then the Cloudera AI runtime role. Blank key
variables are ignored so an empty prototype form does not hide the role.
"""

import os
import threading

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from backend.errors import BadRequest
from backend.settings import model_concurrency, model_timeout_seconds, prompt_cache

_PROFILE_PREFIXES = ("us", "eu", "apac", "jp", "au", "ca", "global", "us-gov")
_BLANK_KEYS = ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN")

_clients: dict = {}
_clients_lock = threading.Lock()
_CACHE_POINT = {"cachePoint": {"type": "default"}}
# Models that refused cache points; they are sent without them from then on.
_no_cache: set[str] = set()


def client(service: str, creds: dict):
    for name in _BLANK_KEYS:
        if os.environ.get(name, "").strip() == "":
            os.environ.pop(name, None)
    kwargs = {"region_name": creds["region"]}
    if creds.get("access_key_id"):
        kwargs["aws_access_key_id"] = creds["access_key_id"]
        kwargs["aws_secret_access_key"] = creds["secret_access_key"]
        kwargs["aws_session_token"] = creds.get("session_token")
    key = (service, *sorted((name, str(value)) for name, value in kwargs.items()))
    with _clients_lock:
        if key not in _clients:
            if len(_clients) >= 16:
                _clients.clear()
            # Clients are safe to share between threads; sessions are not, so each gets its own.
            config = Config(max_pool_connections=max(64, model_concurrency() * 2), connect_timeout=10, read_timeout=model_timeout_seconds(),
                            retries={"max_attempts": 8, "mode": "adaptive"})
            _clients[key] = boto3.session.Session().client(service, config=config, **kwargs)
        return _clients[key]


def _messages(messages: list[dict]) -> list[dict]:
    """Converse wants strict user/assistant alternation, with tool results inside a user turn."""
    out: list[dict] = []
    for message in messages:
        role = message["role"]
        if role == "tool":
            block = {"toolResult": {"toolUseId": message["tool_call_id"], "content": [{"text": message["content"] or "(empty)"}]}}
            if message.get("is_error"):
                block["toolResult"]["status"] = "error"
            blocks, role = [block], "user"
        elif role == "assistant":
            blocks = list(message.get("reasoning_blocks") or [])
            blocks += [{"text": message["content"]}] if message.get("content") else []
            blocks += [{"toolUse": {"toolUseId": c["id"], "name": c["name"], "input": c["arguments"]}} for c in message.get("tool_calls") or []]
        else:
            blocks = [{"text": message.get("content") or "(empty)"}]
        if out and out[-1]["role"] == role:
            out[-1]["content"].extend(blocks)
        else:
            out.append({"role": role, "content": blocks})
    return out


def chat(creds: dict, model: str, system: str, messages: list[dict], tools: list[dict], options: dict) -> dict:
    """One model turn. Returns {"text", "tool_calls": [{"id", "name", "arguments"}], "usage"}."""
    runtime = client("bedrock-runtime", creds)
    report = options.get("progress")
    if report:
        report({"phase": "sending", "chars": int(options.get("context_chars") or 0)})
    thinking = options.get("thinking")
    max_tokens = int(options.get("max_tokens") or 2000)
    inference: dict = {"maxTokens": max_tokens}
    kwargs: dict = {"modelId": model, "messages": _messages(messages), "inferenceConfig": inference}
    if thinking:
        # With thinking on, Claude only allows the default temperature and needs room for the answer after the thinking budget.
        inference["maxTokens"] = max(max_tokens, thinking["budget_tokens"] + 4000)
        if "claude" in model.lower() or "anthropic" in model.lower():
            kwargs["additionalModelRequestFields"] = {"thinking": {"type": "enabled", "budget_tokens": thinking["budget_tokens"]}}
        else:
            kwargs["additionalModelRequestFields"] = {"reasoningConfig": {"type": "enabled", "maxReasoningEffort": thinking["effort"]}}
    else:
        inference["temperature"] = float(options.get("temperature", 0.2))
    if system:
        kwargs["system"] = [{"text": system}]
    if tools:
        kwargs["toolConfig"] = {
            "tools": [
                {"toolSpec": {"name": tool["name"], "description": tool["description"], "inputSchema": {"json": tool["parameters"]}}}
                for tool in tools
            ]
        }
    cache = prompt_cache() and model not in _no_cache
    try:
        try:
            response = runtime.converse(**(_with_cache_points(kwargs) if cache else kwargs))
        except ClientError as exc:
            if not cache or "cache" not in str(exc).lower():
                raise
            _no_cache.add(model)
            response = runtime.converse(**kwargs)
    except (BotoCoreError, ClientError) as exc:
        hint = " This model may not support thinking; turn thinking off for this agent." if thinking else ""
        raise BadRequest(f"Amazon Bedrock rejected the chat request: {exc}{_profile_hint(exc, model)}{hint}") from exc
    parts = response.get("output", {}).get("message", {}).get("content", [])
    text = "".join(part.get("text", "") for part in parts).strip()
    calls = [
        {"id": part["toolUse"]["toolUseId"], "name": part["toolUse"]["name"], "arguments": part["toolUse"].get("input") or {}}
        for part in parts
        if "toolUse" in part
    ]
    usage = response.get("usage", {})
    thoughts = [part["reasoningContent"]["reasoningText"]["text"].strip() for part in parts if part.get("reasoningContent", {}).get("reasoningText", {}).get("text")]
    blocks = [part for part in parts if "reasoningContent" in part]
    return {"text": text, "thinking": thoughts, "reasoning_blocks": blocks, "tool_calls": calls,
            "usage": _usage(usage)}


def _usage(usage: dict) -> dict:
    """Bedrock counts tokens read from or written to the prompt cache apart from inputTokens; all of them were sent."""
    read, written = usage.get("cacheReadInputTokens", 0) or 0, usage.get("cacheWriteInputTokens", 0) or 0
    return {"input": (usage.get("inputTokens", 0) or 0) + read + written, "output": usage.get("outputTokens", 0) or 0, "cached": read}


def _with_cache_points(kwargs: dict) -> dict:
    """Mark the instructions, the tool list and the conversation so far as cacheable. Each agent turn only adds to the end, so the next
    turn reads all of it from the cache. Parts below the model's minimum size are simply not cached."""
    marked = {**kwargs}
    if marked.get("system"):
        marked["system"] = [*marked["system"], _CACHE_POINT]
    if marked.get("toolConfig"):
        marked["toolConfig"] = {**marked["toolConfig"], "tools": [*marked["toolConfig"]["tools"], _CACHE_POINT]}
    messages = marked.get("messages") or []
    if messages:
        last = messages[-1]
        marked["messages"] = [*messages[:-1], {**last, "content": [*last["content"], _CACHE_POINT]}]
    return marked


def _profile_hint(exc: Exception, model: str) -> str:
    """Newer models can only be called through an inference profile id, not the bare model id."""
    if "inference profile" not in str(exc) or model.startswith("arn:"):
        return ""
    bare = model.split(".", 1)[1] if model.split(".", 1)[0] in _PROFILE_PREFIXES else model
    return (
        f" This model needs an inference profile id. Add a region prefix, for example "
        f"us.{bare}, eu.{bare} or global.{bare}, or paste the inference profile ARN."
    )
