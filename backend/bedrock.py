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

_PROFILE_PREFIXES = ("us", "eu", "apac", "jp", "au", "ca", "global", "us-gov")
_BLANK_KEYS = ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN")

_clients: dict = {}
_clients_lock = threading.Lock()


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
            config = Config(max_pool_connections=64, retries={"max_attempts": 8, "mode": "adaptive"})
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
            blocks = [{"text": message["content"]}] if message.get("content") else []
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
    kwargs: dict = {
        "modelId": model,
        "messages": _messages(messages),
        "inferenceConfig": {"maxTokens": int(options.get("max_tokens") or 2000), "temperature": float(options.get("temperature", 0.2))},
    }
    if system:
        kwargs["system"] = [{"text": system}]
    if tools:
        kwargs["toolConfig"] = {
            "tools": [
                {"toolSpec": {"name": tool["name"], "description": tool["description"], "inputSchema": {"json": tool["parameters"]}}}
                for tool in tools
            ]
        }
    try:
        response = runtime.converse(**kwargs)
    except (BotoCoreError, ClientError) as exc:
        raise BadRequest(f"Amazon Bedrock rejected the chat request: {exc}{_profile_hint(exc, model)}") from exc
    parts = response.get("output", {}).get("message", {}).get("content", [])
    text = "".join(part.get("text", "") for part in parts).strip()
    calls = [
        {"id": part["toolUse"]["toolUseId"], "name": part["toolUse"]["name"], "arguments": part["toolUse"].get("input") or {}}
        for part in parts
        if "toolUse" in part
    ]
    usage = response.get("usage", {})
    return {"text": text, "tool_calls": calls, "usage": {"input": usage.get("inputTokens", 0), "output": usage.get("outputTokens", 0)}}


def _profile_hint(exc: Exception, model: str) -> str:
    """Newer models can only be called through an inference profile id, not the bare model id."""
    if "inference profile" not in str(exc) or model.startswith("arn:"):
        return ""
    bare = model.split(".", 1)[1] if model.split(".", 1)[0] in _PROFILE_PREFIXES else model
    return (
        f" This model needs an inference profile id. Add a region prefix, for example "
        f"us.{bare}, eu.{bare} or global.{bare}, or paste the inference profile ARN."
    )
