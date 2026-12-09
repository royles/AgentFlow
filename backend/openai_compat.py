"""OpenAI client API: chat completions with tool calling, through the `openai` SDK.

Any server that speaks the OpenAI API works by setting a base URL: OpenAI,
Azure OpenAI's v1 endpoint, vLLM, Ollama, or Cloudera AI Inference.
"""

import json
import random
import threading
import time

import openai
from openai import OpenAI, _base_client

from backend.errors import BadRequest
from backend.settings import model_retries, model_stream, model_timeout_seconds, openai_extra_body

# The HTTP library the SDK is built on (httpx, or httpx2 in newer releases): errors raised while reading a stream come from it.
_http = getattr(_base_client, "httpx2", None) or getattr(_base_client, "httpx")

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
            _clients[key] = OpenAI(api_key=creds["api_key"], base_url=creds["base_url"], max_retries=0,
                                   timeout=openai.Timeout(model_timeout_seconds(), connect=15.0))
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
    """One model turn. Returns {"text", "tool_calls": [{"id", "name", "arguments"}], "usage", "thinking", "timing"}.

    `options` may carry `progress`, called with what the call is doing (tokens so far, a retry), and `stop`, an event set when
    the caller stops waiting, so retries end with it."""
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
    extra = openai_extra_body()
    if extra:
        kwargs["extra_body"] = extra
    progress, stop = options.get("progress") or (lambda _info: None), options.get("stop")
    chars = int(options.get("context_chars") or 0)
    progress({"phase": "sending", "chars": chars})
    client = _client(creds)
    retries = model_retries()
    for attempt in range(retries + 1):
        try:
            return _stream(client, kwargs, progress, stop, chars) if model_stream() else _once(client, kwargs)
        except (openai.APITimeoutError, _http.TimeoutException) as exc:
            raise BadRequest(f"The model sent nothing for {model_timeout_seconds()} s (AGENTFLOW_MODEL_TIMEOUT_SECONDS), so the call was given up. "
                             "The server may be overloaded, or the model may be slow to start a long reply.") from exc
        except _RETRYABLE as exc:
            if attempt == retries:
                raise BadRequest(f"The model endpoint was still refusing or dropping the call after {retries} retries: {_brief(exc)}") from exc
            wait = _retry_after(exc, attempt)
            progress({"retry": attempt + 1, "of": retries, "reason": _brief(exc), "wait_s": round(wait, 1)})
            if stop is None:
                time.sleep(wait)
            elif stop.wait(wait):
                raise BadRequest("Stopped while waiting to retry the model call.") from exc
        except openai.OpenAIError as exc:
            hint = " This model may not support thinking; turn thinking off for this agent." if thinking else ""
            raise BadRequest(f"The OpenAI endpoint rejected the chat request: {exc}{hint}") from exc
    raise BadRequest("The model call did not complete.")


_RETRYABLE = (openai.RateLimitError, openai.InternalServerError, openai.APIConnectionError, _http.TransportError)


def _brief(exc: Exception) -> str:
    status = getattr(exc, "status_code", None)
    return f"HTTP {status}" if status else type(exc).__name__


def _retry_after(exc: Exception, attempt: int) -> float:
    response = getattr(exc, "response", None)
    try:
        asked = float(response.headers.get("retry-after", "")) if response is not None else 0.0
    except ValueError:
        asked = 0.0
    return min(60.0, asked if asked > 0 else min(30.0, 2.0 ** attempt + random.random()))


def _usage(usage, output_fallback: int = 0) -> dict:
    """Tokens sent and received, and how many of those sent the server served from its prompt cache."""
    details = getattr(usage, "prompt_tokens_details", None)
    cached = details.get("cached_tokens") if isinstance(details, dict) else getattr(details, "cached_tokens", 0)
    return {"input": getattr(usage, "prompt_tokens", 0) or 0, "output": getattr(usage, "completion_tokens", 0) or output_fallback, "cached": cached or 0}


def _once(client: OpenAI, kwargs: dict) -> dict:
    began = time.monotonic()
    response = client.chat.completions.create(**kwargs)
    if not response.choices:
        raise BadRequest("The OpenAI endpoint returned no choices.")
    message = response.choices[0].message
    calls = []
    for call in message.tool_calls or []:
        calls.append({"id": call.id, "name": call.function.name, "arguments": _arguments(call.function.arguments)})
    usage = response.usage
    took = int((time.monotonic() - began) * 1000)
    return {
        "text": (message.content or "").strip(),
        "thinking": _thinking(message),
        "tool_calls": calls,
        "usage": _usage(usage),
        "timing": {"first_token_ms": took, "ms": took},
    }


PROGRESS_EVERY = 2.0


def _stream(client: OpenAI, kwargs: dict, progress, stop, chars: int = 0) -> dict:
    """Stream the reply and put it together: text, reasoning and tool calls arrive in pieces. Closing the stream when the caller
    stops waiting tells the server to stop generating."""
    began = time.monotonic()
    try:
        stream = client.chat.completions.create(**kwargs, stream=True, stream_options={"include_usage": True})
    except openai.BadRequestError as exc:
        if "stream_options" not in str(exc):
            raise
        stream = client.chat.completions.create(**kwargs, stream=True)
    # The request has been accepted. Nothing has been generated yet, and the next wait is for the first token.
    progress({"phase": "sent", "chars": chars})
    text, reasoning, calls, usage = [], [], {}, None
    pieces, first, reported = 0, None, began
    with stream:
        for chunk in stream:
            if stop is not None and stop.is_set():
                raise BadRequest("Stopped while the model was replying.")
            if getattr(chunk, "usage", None):
                usage = chunk.usage
            for choice in chunk.choices or []:
                delta = choice.delta
                if delta is None:
                    continue
                extra = getattr(delta, "model_extra", None) or {}
                thought = getattr(delta, "reasoning_content", None) or extra.get("reasoning_content") or extra.get("reasoning")
                if isinstance(thought, str) and thought:
                    reasoning.append(thought)
                    pieces += 1
                if delta.content:
                    text.append(delta.content)
                    pieces += 1
                for call in delta.tool_calls or []:
                    slot = calls.setdefault(call.index if call.index is not None else len(calls), {"id": "", "name": "", "arguments": ""})
                    if call.id:
                        slot["id"] = call.id
                    if call.function is not None:
                        if call.function.name and not slot["name"]:
                            slot["name"] = call.function.name
                        slot["arguments"] += call.function.arguments or ""
                    pieces += 1
            now = time.monotonic()
            if pieces and first is None:
                first = now
            if now - reported >= PROGRESS_EVERY:
                reported = now
                progress({"phase": "receiving" if pieces else "sent", "chars": chars, "tokens": pieces,
                          "thinking": sum(len(part) for part in reasoning) > 0 and not text and not calls,
                          "first_token_s": round(first - began, 1) if first else None})
    ended = time.monotonic()
    if not pieces and usage is None:
        raise BadRequest("The OpenAI endpoint returned an empty reply.")
    thinking = "".join(reasoning).strip()
    return {
        "text": "".join(text).strip(),
        "thinking": [thinking] if thinking else [],
        "tool_calls": [{"id": slot["id"] or f"call_{index}", "name": slot["name"], "arguments": _arguments(slot["arguments"])}
                       for index, slot in sorted(calls.items()) if slot["name"]],
        "usage": _usage(usage, pieces),
        "timing": {"first_token_ms": int(((first or ended) - began) * 1000), "ms": int((ended - began) * 1000)},
    }


def _arguments(raw: str | None) -> dict:
    try:
        arguments = json.loads(raw or "{}")
    except ValueError:
        return {"_invalid_json": raw}
    return arguments if isinstance(arguments, dict) else {"value": arguments}


def _thinking(message) -> list[str]:
    """The model's reasoning, when the server returns it (vLLM, Ollama, DeepSeek and others use `reasoning_content` or `reasoning`)."""
    extra = getattr(message, "model_extra", None) or {}
    for name in ("reasoning_content", "reasoning"):
        value = getattr(message, name, None) or extra.get(name)
        if isinstance(value, str) and value.strip():
            return [value.strip()]
    return []
