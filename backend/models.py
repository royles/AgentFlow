"""Call the configured agent model or judge model, whichever provider hosts it.

Messages use one provider-neutral shape, converted by each provider module:

- {"role": "user", "content": str}
- {"role": "assistant", "content": str, "tool_calls": [{"id", "name", "arguments": dict}], "reasoning_blocks": [...]}
  (`reasoning_blocks` are the provider's own thinking blocks from that turn, sent back unchanged when the model asked for tools)
- {"role": "tool", "tool_call_id": str, "name": str, "content": str, "is_error": bool}

Tools are {"name", "description", "parameters": JSON Schema}.
"""

import json

from backend import bedrock, model_settings, openai_compat
from backend.errors import BadRequest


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
    if section["provider"] == "bedrock":
        return bedrock.chat(model_settings.bedrock_credentials(cfg, role), chosen, system, messages, tools or [], options or {})
    if section["provider"] == "openai":
        return openai_compat.chat(model_settings.openai_credentials(cfg, role), chosen, system, messages, tools or [], options or {})
    raise BadRequest("No agent model is configured. Set one on the Models page." if role == "llm" else "No judge model is configured.")


# Tokens the model may spend thinking, by effort. Bedrock takes a budget; OpenAI-style servers take the effort word.
THINKING_BUDGETS = {"low": 2048, "medium": 6000, "high": 16000}


def thinking_options(thinking: dict) -> dict:
    """The provider-neutral request for extended thinking, from an agent's `thinking` setting."""
    effort = thinking.get("effort") if thinking.get("effort") in THINKING_BUDGETS else "medium"
    return {"effort": effort, "budget_tokens": THINKING_BUDGETS[effort]}


def generate(cfg: dict, prompt: str, role: str = "llm", system: str = "") -> str:
    reply = chat(cfg, system, [{"role": "user", "content": prompt}], role=role, options={"temperature": 0})
    if not reply["text"]:
        raise BadRequest("The model returned an empty reply.")
    return reply["text"]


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
