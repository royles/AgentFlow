"""Try a model setting with a small real request, before or after saving it."""

import time

from backend import judge, model_settings, models
from backend.errors import BadRequest

_CALC = {"name": "calculator", "description": "Evaluate arithmetic.",
         "parameters": {"type": "object", "properties": {"expression": {"type": "string"}}, "required": ["expression"]}}


def run(role: str, draft: dict) -> dict:
    """Test one role using the saved settings with `draft` applied on top.

    A failed provider call is a normal result (ok: false), not an HTTP error.
    Only settings that could never be valid raise BadRequest.
    """
    if role not in model_settings.ROLES:
        raise BadRequest(f"role must be one of: {', '.join(model_settings.ROLES)}.")
    cfg = model_settings.apply_update(model_settings.load(), draft or {})
    section = cfg[role]
    result = {"role": role, "provider": section["provider"], "model": section["model"]}
    if section["provider"] == "none":
        result.update(ok=True, skipped=True, latency_ms=0, detail="No agent model: flows cannot run." if role == "llm" else "No judge: steps are judged only on request.")
        return result
    started = time.monotonic()
    try:
        detail = _check_llm(cfg) if role == "llm" else _check_judge(cfg)
        ok = True
    except Exception as exc:  # providers raise BadRequest; SDKs can raise anything else
        ok = False
        detail = model_settings.redact(str(exc) if isinstance(exc, BadRequest) else f"{type(exc).__name__}: {exc}", cfg)
    result.update(ok=ok, skipped=False, detail=detail, latency_ms=int((time.monotonic() - started) * 1000))
    return result


def _check_llm(cfg: dict) -> str:
    reply = models.chat(cfg, "You are a test.", [{"role": "user", "content": "What is 6 * 7? Use the calculator tool."}], [_CALC])
    if reply["tool_calls"]:
        return f"The model called {reply['tool_calls'][0]['name']}, so tool calling works."
    return f"The model replied without calling the tool, so it may not support tool calling: {reply['text'][:120]}"


def _check_judge(cfg: dict) -> str:
    result = judge.judge_step(
        cfg, "Answer arithmetic questions correctly.", "What is 6 * 7?",
        {"name": "Calculator", "role": "Does arithmetic", "instructions": "Answer with the result."}, "6 * 7 = 42", [],
    )
    return f"The judge returned a {result['verdict']} verdict with score {result['score']:.0%}."
