"""OpenAI client API: chat completions with tool calling, through the `openai` SDK.

Any server that speaks the OpenAI API works by setting a base URL: OpenAI,
Azure OpenAI's v1 endpoint, vLLM, Ollama, or Cloudera AI Inference.
"""

import json
import threading

from openai import OpenAI, OpenAIError

from backend.errors import BadRequest

DEFAULT_BASE_URL = "https://api.openai.com/v1"


_clients: dict[tuple, OpenAI] = {}
_clients_lock = threading.Lock()


def _client(creds: dict) -> OpenAI:
    """One client per endpoint and key, shared by every run, so calls reuse open connections instead of a new TLS handshake each time."""
    key = (creds["base_url"], creds["api_key"])
    with _clients_lock:
        if key not in _clients:
            if len(_clients) >= 16:
                _clients.clear()
            _clients[key] = OpenAI(api_key=creds["api_key"], base_url=creds["base_url"], timeout=120, max_retries=4)
        return _clients[key]


def _messages(system: str, messages: list[dict]) -> list[dict]:
    out: list[dict] = [{"role": "system", "content": system}] if system else []
    for message in messages:
        role = message["role"]
        if role == "tool":
            out.append({"role": "tool", "tool_call_id": message["tool_call_id"], "content": message["content"]})
        elif role == "assistant" and message.get("tool_calls"):
            out.append(
                {
                    "role": "assistant",
                    "content": message.get("content") or None,
                    "tool_calls": [
                        {"id": call["id"], "type": "function", "function": {"name": call["name"], "arguments": json.dumps(call["arguments"])}}
                        for call in message["tool_calls"]
                    ],
                }
            )
        else:
            out.append({"role": role, "content": message.get("content") or ""})
    return out


def chat(creds: dict, model: str, system: str, messages: list[dict], tools: list[dict], options: dict) -> dict:
    """One model turn. Returns {"text", "tool_calls": [{"id", "name", "arguments"}], "usage"}."""
    kwargs: dict = {"model": model, "messages": _messages(system, messages)}
    if tools:
        kwargs["tools"] = [
            {"type": "function", "function": {"name": tool["name"], "description": tool["description"], "parameters": tool["parameters"]}}
            for tool in tools
        ]
    thinking = options.get("thinking")
    if thinking:
        # Reasoning models take an effort level and reject a temperature.
        kwargs["reasoning_effort"] = thinking["effort"]
    elif options.get("temperature") is not None:
        kwargs["temperature"] = options["temperature"]
    if options.get("max_tokens"):
        kwargs["max_tokens"] = options["max_tokens"]
    try:
        response = _client(creds).chat.completions.create(**kwargs)
    except OpenAIError as exc:
        hint = " This model may not support thinking; turn thinking off for this agent." if thinking else ""
        raise BadRequest(f"The OpenAI endpoint rejected the chat request: {exc}{hint}") from exc
    if not response.choices:
        raise BadRequest("The OpenAI endpoint returned no choices.")
    message = response.choices[0].message
    calls = []
    for call in message.tool_calls or []:
        try:
            arguments = json.loads(call.function.arguments or "{}")
        except ValueError:
            arguments = {"_invalid_json": call.function.arguments}
        calls.append({"id": call.id, "name": call.function.name, "arguments": arguments if isinstance(arguments, dict) else {"value": arguments}})
    usage = response.usage
    return {
        "text": (message.content or "").strip(),
        "thinking": _thinking(message),
        "tool_calls": calls,
        "usage": {"input": getattr(usage, "prompt_tokens", 0) or 0, "output": getattr(usage, "completion_tokens", 0) or 0},
    }


def _thinking(message) -> list[str]:
    """The model's reasoning, when the server returns it (vLLM, Ollama, DeepSeek and others use `reasoning_content` or `reasoning`)."""
    extra = getattr(message, "model_extra", None) or {}
    for name in ("reasoning_content", "reasoning"):
        value = getattr(message, name, None) or extra.get(name)
        if isinstance(value, str) and value.strip():
            return [value.strip()]
    return []
