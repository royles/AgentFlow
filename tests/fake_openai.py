"""A tiny OpenAI-compatible chat server for tests and local UI checks.

It behaves just enough like a tool-calling model to drive every part of a flow:

- judge prompts get a JSON verdict (override with `judge_replies`)
- permission context checks get "suitable" (override with `context_replies`)
- the flow designer prompt gets a valid two-agent flow
- with tools offered and none called yet, it calls one: choose_route (matching a
  word from the request), an ask_* collaborator, the calculator for arithmetic in
  the request, or notes_write
- otherwise it answers as the agent named in the system prompt, quoting tool results

Run it alone for a local demo: `python3 -m tests.fake_openai 8100`.
"""

import asyncio
import json
import re
import sys

from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse

app = FastAPI()
calls: list[dict] = []
judge_replies: list[str] = []
self_review_replies: list[str] = []
context_replies: list[str] = []

_JUDGE_PASS = {"goal_alignment": 5, "intent_fidelity": 5, "role_adherence": 4, "quality": 4, "verdict": "pass",
               "reason": "Stays on the user's request and does its job.", "concerns": [], "feedback": ""}
_RUN_PASS = {"fulfilment": 5, "intent_fidelity": 5, "goal_alignment": 4, "verdict": "pass", "reason": "Answers what was asked.", "concerns": []}
_DRAFT = {
    "name": "Trip planner", "description": "Plans a short trip.", "goal": "Plan a trip that fits the user's budget and dates.",
    "nodes": [
        {"id": "input", "type": "input"},
        {"id": "planner", "type": "agent", "data": {"name": "Planner", "role": "Drafts the itinerary", "instructions": "Plan the days.", "tools": ["current_time"]}},
        {"id": "budget", "type": "agent", "data": {"name": "Budget checker", "role": "Checks costs", "instructions": "Add up costs.", "tools": ["calculator"]}},
        {"id": "output", "type": "output"},
    ],
    "edges": [{"source": "input", "target": "planner"}, {"source": "planner", "target": "budget"}, {"source": "budget", "target": "output"}],
}


def _text(content) -> str:
    if isinstance(content, list):
        return " ".join(part.get("text", "") for part in content if isinstance(part, dict))
    return str(content or "")


def _reply(body: dict, content: str | None = None, tool_calls: list | None = None) -> dict:
    message = {"role": "assistant", "content": content}
    if body.get("reasoning_effort"):
        message["reasoning_content"] = f"Thinking at {body['reasoning_effort']} effort before replying."
    if tool_calls:
        message["tool_calls"] = [
            {"id": f"call_{index}_{len(calls)}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
            for index, (name, args) in enumerate(tool_calls)
        ]
    return {
        "id": "chatcmpl-fake", "object": "chat.completion", "created": 0, "model": body.get("model", "fake"),
        "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls" if tool_calls else "stop"}],
        "usage": {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20},
    }


@app.post("/v1/chat/completions")
async def chat(request: Request):
    body = await request.json()
    calls.append({"auth": request.headers.get("authorization"), "body": body})
    reply = await _answer(body)
    if body.get("stream"):
        return StreamingResponse(_chunks(reply, body), media_type="text/event-stream")
    return reply


async def _chunks(reply: dict, body: dict):
    """The same reply as server-sent events, in small pieces, the way a streaming server sends it."""
    message = reply["choices"][0]["message"]

    def event(delta: dict, finish: str | None = None) -> str:
        chunk = {"id": reply["id"], "object": "chat.completion.chunk", "created": 0, "model": reply["model"],
                 "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
        return f"data: {json.dumps(chunk)}\n\n"

    yield event({"role": "assistant"})
    reasoning = message.get("reasoning_content") or ""
    for start in range(0, len(reasoning), 8):
        yield event({"reasoning_content": reasoning[start:start + 8]})
    content = message.get("content") or ""
    for start in range(0, len(content), 8):
        yield event({"content": content[start:start + 8]})
    for index, call in enumerate(message.get("tool_calls") or []):
        arguments = call["function"]["arguments"]
        yield event({"tool_calls": [{"index": index, "id": call["id"], "type": "function", "function": {"name": call["function"]["name"], "arguments": ""}}]})
        for start in range(0, len(arguments), 10):
            yield event({"tool_calls": [{"index": index, "function": {"arguments": arguments[start:start + 10]}}]})
    yield event({}, reply["choices"][0]["finish_reason"])
    if (body.get("stream_options") or {}).get("include_usage"):
        yield f"data: {json.dumps({'id': reply['id'], 'object': 'chat.completion.chunk', 'created': 0, 'model': reply['model'], 'choices': [], 'usage': reply['usage']})}\n\n"
    yield "data: [DONE]\n\n"


async def _answer(body: dict) -> dict:
    messages = body.get("messages", [])
    system = next((_text(m["content"]) for m in messages if m["role"] == "system"), "")
    user = "\n".join(_text(m.get("content")) for m in messages if m["role"] == "user")
    first_user = next((_text(m.get("content")) for m in messages if m["role"] == "user"), "")
    if "<grant_context_check>" in first_user:
        if context_replies:
            return _reply(body, context_replies.pop(0))
        return _reply(body, json.dumps({"suitable": True, "confidence": 0.95, "reason": "Same kind of action."}))
    if "impartial judge" in first_user:
        if judge_replies:
            return _reply(body, judge_replies.pop(0))
        return _reply(body, json.dumps(_RUN_PASS if "<final_answer>" in first_user else _JUDGE_PASS))
    if "<self_review>" in first_user:
        if self_review_replies:
            return _reply(body, self_review_replies.pop(0))
        draft = re.search(r"Your draft output:\n(.*?)\n\nEvaluate", first_user, re.DOTALL)
        return _reply(body, f"ASSESSMENT: Matches the request.\nVERDICT: KEEP\nOUTPUT:\n{draft.group(1) if draft else ''}")
    if "You design multi-agent workflows" in first_user:
        return _reply(body, json.dumps(_DRAFT))
    tools = {tool["function"]["name"]: tool["function"] for tool in body.get("tools") or []}
    tool_results = [m for m in messages if m["role"] == "tool"]
    request_match = re.search(r"<original_request>\n(.*?)\n</original_request>", first_user, re.DOTALL)
    original = request_match.group(1) if request_match else first_user
    if "[slow]" in original:
        await asyncio.sleep(6)
    revisions = [m for m in tool_results if "asked for changes" in _text(m.get("content"))]
    if revisions and "notes_write" in tools and len(revisions) == len(tool_results):
        return _reply(body, None, [("notes_write", {"key": "finding", "value": f"revised {len(revisions)}: {original[:80]}"})])
    if tools and not tool_results:
        if "choose_route" in tools:
            labels = tools["choose_route"]["parameters"]["properties"]["route"]["enum"]
            chosen = next((label for label in labels if label.lower() in original.lower()), labels[-1])
            return _reply(body, None, [("choose_route", {"route": chosen, "reason": "matched the request"})])
        if "ask_user" in tools and "[assume]" in original:
            return _reply(body, None, [("ask_user", {"assumptions": [
                {"assumption": "The report covers the UK only.", "evidence": "No region was given.", "question": "Is it the UK only?"},
                {"assumption": "Figures are for 2026."}]})])
        if "ask_user" in tools and "[ask]" in original:
            return _reply(body, None, [("ask_user", {"question": "Which format?", "choices": ["PDF", "Slides"]})])
        searching = re.search(r"\[search: (.*?)\]", original)
        if "web_search" in tools and searching:
            return _reply(body, None, [("web_search", {"query": searching.group(1)})])
        asks = [name for name in tools if name.startswith("ask_") and name != "ask_user"]
        if asks:
            return _reply(body, None, [(name, {"request": f"Help with: {original[:200]}"}) for name in asks])
        remote = [name for name in tools if "__" in name]
        if remote:
            return _reply(body, None, [(remote[0], {})])
        if "calculator" in tools and "[parallel]" in original:
            return _reply(body, None, [("calculator", {"expression": "1 + 1"}), ("calculator", {"expression": "2 * 3"}), ("current_time", {})])
        expression = re.search(r"\d[\d\s.+\-*/()]*[+\-*/][\d\s.+\-*/()]*\d", user)
        if "calculator" in tools and expression:
            return _reply(body, None, [("calculator", {"expression": expression.group(0).strip()})])
        if "notes_write" in tools:
            return _reply(body, None, [("notes_write", {"key": "finding", "value": original[:100]})])
    name = re.search(r"You are (.+?), one agent", system)
    who = name.group(1) if name else "Assistant"
    if "single word" in user:
        return _reply(body, "ready")
    if tool_results:
        return _reply(body, f"{who}: based on the tools, " + "; ".join(_text(m["content"])[:200] for m in tool_results))
    return _reply(body, f"{who}: my answer to '{original[:120]}'.")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[1]) if len(sys.argv) > 1 else 8100)
