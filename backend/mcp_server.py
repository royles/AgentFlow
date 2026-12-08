"""MCP tools so other agents and harnesses can call agent flows.

The tools call the same functions as the REST API and run as the signed-in user.
The endpoint is Streamable HTTP at /mcp on the same port as the UI.
"""

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations

from backend import approvals, flow_service, flowspec, flows, questions, runs
from backend.errors import BadRequest, Forbidden, NotFound
from backend.settings import mcp_allowed_hosts

mcp = MCPServer(
    "AgentFlow",
    instructions=(
        "AgentFlow runs multi-agent flows that users have designed. Call list_flows to see what is available, "
        "then run_flow with the user's request. Each run returns the final output, a trace of the agents that worked "
        "on it, and judge verdicts that check each agent stayed on the user's goal. Pass conversation_id back to keep "
        "a multi-turn chat with a flow."
    ),
)


def transport_security() -> TransportSecuritySettings:
    """Allow loopback, plus any hosts named in AGENTFLOW_MCP_ALLOWED_HOSTS.

    On Cloudera AI the public application hostname is assigned at deploy time
    and the process only binds to loopback, so host checking is turned off there
    unless allowed hosts are set. CDSW_MASTER_IP stays allowed.
    """
    import os

    extra = mcp_allowed_hosts()
    if os.environ.get("CDSW_APP_PORT", "").strip() and not extra:
        return TransportSecuritySettings(enable_dns_rebinding_protection=False)
    hosts = ["127.0.0.1", "127.0.0.1:*", "localhost", "localhost:*", "[::1]", "[::1]:*"]
    origins = ["http://127.0.0.1", "http://127.0.0.1:*", "http://localhost", "http://localhost:*", "http://[::1]", "http://[::1]:*"]
    for item in extra:
        hosts.append(item)
        if ":" not in item:
            hosts.append(f"{item}:*")
        origins.extend([f"http://{item}", f"https://{item}", f"http://{item}:*", f"https://{item}:*"])
    master = os.environ.get("CDSW_MASTER_IP", "").strip()
    if master:
        hosts.extend([master, f"{master}:*"])
        origins.extend([f"http://{master}", f"http://{master}:*", f"https://{master}", f"https://{master}:*"])
    return TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=hosts, allowed_origins=origins)


def _guard(func):
    try:
        return func()
    except (BadRequest, Forbidden, NotFound) as exc:
        raise ToolError(str(exc)) from exc


def _ask(item: dict) -> dict:
    return {
        "approval_id": item["id"], "agent": item["agent"], "action": item["summary"], "tool": item["tool"]["name"], "impact": item["impact"],
        "arguments": item["arguments"], "expires_at": item["expires_at"], "can_review": item["can_review"],
        "grant_scopes": item["grant_scopes"], "answer_with": "decide_approval",
    }


def _question(item: dict) -> dict:
    return {
        "question_id": item["id"], "agent": item["agent"], "question": item["question"], "choices": item["choices"], "multiple": item["multiple"],
        **({"assumptions": [{k: a[k] for k in ("id", "assumption", "evidence", "question")} for a in item["assumptions"]],
            "how_to_answer": "answer_question with `assumptions`: one {id, response: confirm|correct|unknown, text} for each"} if item["assumptions"] else {}),
        "allow_other": item["allow_other"], "expires_at": item["expires_at"], "answer_with": "answer_question",
    }


def _summary(run: dict) -> dict:
    waiting = [_ask(item) for item in run.get("pending_approvals", [])]
    asking = [_question(item) for item in run.get("pending_questions", [])]
    return {
        "run_id": run["id"], "status": run["status"], "flow": run["flow_name"], "output": run["output"], "error": run["error"],
        "conversation_id": run["conversation_id"], "elapsed_ms": run["elapsed_ms"], "judgement": run["judgement"], "outcome": run.get("outcome", ""),
        **({"waiting_for_approval": waiting, "next": "A person must answer first: call decide_approval for each, then get_run."} if waiting else {}),
        **({"waiting_for_input": asking, "next_input": "An agent asked the person a question: ask them, then call answer_question for each, then get_run."} if asking else {}),
        "steps": [
            {"agent": step["name"], "kind": step["kind"], "attempt": step["attempt"], "status": step["status"],
             "tools_used": [call["name"] for call in step["tool_calls"]],
             "verdict": (step["judgement"] or {}).get("verdict"), "score": (step["judgement"] or {}).get("score")}
            for step in run["steps"]
        ],
    }


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True))
def list_flows() -> dict:
    """List the agent flows you can run: your own and shared ones, with their goal and agents."""
    listed = [item for item in flows.list_flows() if "mcp" in flowspec.accepted_channels(flows.get_flow(item["id"])["spec"])]
    return {"flows": [{k: item[k] for k in ("id", "name", "description", "goal", "agents", "visibility", "owner")} for item in listed]}


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True))
def describe_flow(flow: str) -> dict:
    """Show one flow's goal, agents (with roles and tools) and how they connect. flow is an id or a unique name."""
    item = _guard(lambda: flows.get_flow(flow))
    spec = item["spec"]
    return {
        "id": item["id"], "name": item["name"], "goal": item["goal"], "description": item["description"], "version": item["version"],
        "agents": [{"id": n["id"], "name": n["data"]["name"], "role": n["data"]["role"], "tools": n["data"]["tools"],
                    "router": n["data"]["router"], "collaborators": n["data"]["collaborators"]} for n in spec["nodes"] if n["type"] == "agent"],
        "edges": [{"from": e["source"], "to": e["target"], "label": e["label"]} for e in spec["edges"]],
        "accepts_requests_from": [flowspec.CHANNEL_NAMES[c] for c in flowspec.accepted_channels(spec)],
    }


@mcp.tool(annotations=ToolAnnotations(open_world_hint=True))
async def run_flow(flow: str, input: str, conversation_id: str = "", timeout_seconds: int = 300) -> dict:
    """Run an agent flow on a request and wait for the answer.

    flow: flow id or unique name. input: the request, as the user would type it.
    conversation_id: pass the value from an earlier reply to continue that chat, so the
    agents see the earlier turns. Returns the output, each agent step with the tools it
    used and its judge verdict, and the run_id. If the run is still going when the
    timeout passes, status is "running": call get_run later with the run_id. If an agent needs
    approval first, status is "waiting" and waiting_for_approval lists what to decide with
    decide_approval. If an agent asks the person a question, status is "waiting" and waiting_for_input lists it: ask the person, then call answer_question. outcome is "partial" when a refused action meant some work was not done.
    """
    payload = {"input": input, "conversation_id": conversation_id, "wait": True, "timeout": timeout_seconds, "chat": bool(conversation_id)}
    try:
        run = await runs.start_and_wait(flow, payload, "mcp")
    except (BadRequest, Forbidden, NotFound) as exc:
        raise ToolError(str(exc)) from exc
    return _summary(run)


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True))
def get_run(run_id: str) -> dict:
    """The status, output, agent steps and judge verdicts of a run started earlier."""
    return _summary(_guard(lambda: runs.get_run(run_id)))


@mcp.tool(annotations=ToolAnnotations(idempotent_hint=True, destructive_hint=True))
def cancel_run(run_id: str) -> dict:
    """Stop a run that is queued, running or waiting for approval. Work already done is kept in the trace; the run ends as "cancelled".
    Anything a tool had already started when you stopped it is not undone."""
    return _summary(_guard(lambda: (runs.cancel(run_id), runs.get_run(run_id))[1]))


@mcp.tool(annotations=ToolAnnotations(idempotent_hint=True))
def rate_run(run_id: str, rating: str, comment: str = "") -> dict:
    """Record feedback on a run: rating "up", "down", or "none" to withdraw it, with an optional comment."""
    run = _guard(lambda: runs.rate(run_id, rating, comment))
    return {"run_id": run_id, "rating": run["rating"] or "none"}


@mcp.tool()
def decide_approval(approval_id: str, decision: str, note: str = "", scope: str = "tool", expires_days: int = 30) -> dict:
    """Answer a request in a run's waiting_for_approval list. Only the person who started the run can answer.

    decision: "accept" (do it this once), "review" (not yet: note says what to change, and the agent revises and asks again),
    "always_accept" (accept, and allow this kind of action later: scope is "exact" or "tool", expires_days is how long),
    or "reject" (do not do it: the agent finds another way, or reports what is left).
    """
    item = _guard(lambda: approvals.decide(approval_id, decision, note, None, scope, expires_days, via="mcp"))
    return {"approval_id": item["id"], "status": item["status"], "decision": item["decision"], "run_id": item["root_run_id"]}


@mcp.tool()
def answer_question(question_id: str, text: str = "", choices: list[str] | None = None, assumptions: list[dict] | None = None) -> dict:
    """Answer a question an agent put to the person, from a run's waiting_for_input list. Only the person who started the run can answer.

    Ask the person first; do not guess their answer. If the question has choices, pass the ones they picked in `choices`
    (one, or several when `multiple` is true); `text` is their own words, accepted when `allow_other` is true or there are no choices.
    If the question lists assumptions, answer every one in `assumptions`: {"id": "a1", "response": "confirm" | "correct" | "unknown", "text": "what it
    should be instead"} (text only with "correct"). "unknown" means the person cannot say, and the agent carries on with it as a stated assumption.
    """
    item = _guard(lambda: questions.answer(question_id, choices, text, via="mcp", items=assumptions))
    return {"question_id": item["id"], "status": item["status"], "run_id": item["root_run_id"]}


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True))
def list_peers() -> dict:
    """Other Flow services in this workspace (such as DocFlow, ChartFlow and AgentFlow), what each offers and its MCP URL.

    Empty unless a registry such as WeaveFlow has shared them. Use it to point a user at the right service.
    """
    return flow_service.peers()
