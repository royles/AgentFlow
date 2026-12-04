"""MCP tools so other agents and harnesses can call agent flows.

The tools call the same functions as the REST API and run as the signed-in user.
The endpoint is Streamable HTTP at /mcp on the same port as the UI.
"""

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations

from backend import flows, runs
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
        raise ValueError(str(exc)) from exc


def _summary(run: dict) -> dict:
    return {
        "run_id": run["id"], "status": run["status"], "flow": run["flow_name"], "output": run["output"], "error": run["error"],
        "conversation_id": run["conversation_id"], "elapsed_ms": run["elapsed_ms"], "judgement": run["judgement"],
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
    return {"flows": [{k: item[k] for k in ("id", "name", "description", "goal", "agents", "visibility", "owner")} for item in flows.list_flows()]}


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
    }


@mcp.tool(annotations=ToolAnnotations(open_world_hint=True))
def run_flow(flow: str, input: str, conversation_id: str = "", timeout_seconds: int = 300) -> dict:
    """Run an agent flow on a request and wait for the answer.

    flow: flow id or unique name. input: the request, as the user would type it.
    conversation_id: pass the value from an earlier reply to continue that chat, so the
    agents see the earlier turns. Returns the output, each agent step with the tools it
    used and its judge verdict, and the run_id. If the run is still going when the
    timeout passes, status is "running": call get_run later with the run_id.
    """
    payload = {"input": input, "conversation_id": conversation_id, "wait": True, "timeout": timeout_seconds, "chat": bool(conversation_id)}
    return _summary(_guard(lambda: runs.start(flow, payload, "mcp")))


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True))
def get_run(run_id: str) -> dict:
    """The status, output, agent steps and judge verdicts of a run started earlier."""
    return _summary(_guard(lambda: runs.get_run(run_id)))


@mcp.tool(annotations=ToolAnnotations(idempotent_hint=True))
def rate_run(run_id: str, rating: str, comment: str = "") -> dict:
    """Record feedback on a run: rating "up", "down", or "none" to withdraw it, with an optional comment."""
    run = _guard(lambda: runs.rate(run_id, rating, comment))
    return {"run_id": run_id, "rating": run["rating"] or "none"}
