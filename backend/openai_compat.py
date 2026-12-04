"""OpenAI client API: chat completions with tool calling, through the `openai` SDK.

Any server that speaks the OpenAI API works by setting a base URL: OpenAI,
Azure OpenAI's v1 endpoint, vLLM, Ollama, or Cloudera AI Inference.
"""

import json

from openai import OpenAI, OpenAIError

from backend.errors import BadRequest

DEFAULT_BASE_URL = "https://api.openai.com/v1"


def _client(creds: dict) -> OpenAI:
    return OpenAI(api_key=creds["api_key"], base_url=creds["base_url"], timeout=120, max_retries=4)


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
    if options.get("temperature") is not None:
        kwargs["temperature"] = options["temperature"]
    if options.get("max_tokens"):
        kwargs["max_tokens"] = options["max_tokens"]
    try:
        response = _client(creds).chat.completions.create(**kwargs)
    except OpenAIError as exc:
        raise BadRequest(f"The OpenAI endpoint rejected the chat request: {exc}") from exc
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
        "tool_calls": calls,
        "usage": {"input": getattr(usage, "prompt_tokens", 0) or 0, "output": getattr(usage, "completion_tokens", 0) or 0},
    }
