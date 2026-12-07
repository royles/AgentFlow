"""The shape of a flow, and the rules a flow must follow before it can be saved or run.

A flow is a goal plus a directed acyclic graph:

- one `input` node: the request from the chat, the API, MCP or a schedule
- `agent` nodes: an LLM with instructions, tools, and optional collaborators
- `tool` nodes: one tool run directly, with fixed arguments and no model deciding
- `approval` nodes: a person checks the work before the flow goes on
- one `output` node: what the caller gets back

An edge passes the source agent's output to the target. A node with several
incoming edges waits for all of them (a join). Several outgoing edges run in
parallel (a fan-out), unless the agent is a router: then it picks one edge by its
label and the other branches are skipped.

An agent may also list collaborators: other agent nodes it can consult as tools
while it works (agents as tools). An agent node with no edges is a helper that
is only reached that way.

Each agent can have a judge gate: its output is scored against the flow's goal
and the original request, and retried with the judge's feedback when the score
is below the threshold (evaluator-optimizer).
"""

import copy
import re

from backend.builtin_tools import BUILTINS
from backend.errors import BadRequest

MAX_NODES = 40
NODE_ID = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
TOOL_REF = re.compile(r"^(mcp:[A-Za-z0-9_]{1,40}(/[^\s]{1,128})?|flow:[A-Za-z0-9_]{1,40}|custom:[A-Za-z0-9_]{1,40})$")
NODE_TYPES = ("input", "agent", "tool", "approval", "output")
# How a request reaches a flow: the web app chat, the REST API, MCP, or a schedule.
CHANNELS = ("ux", "api", "mcp", "schedule")
CHANNEL_NAMES = {"ux": "UX", "api": "API", "mcp": "MCP", "schedule": "schedules"}


def join_names(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]

AGENT_DEFAULTS = {
    "name": "Agent",
    "role": "",
    "instructions": "",
    "tools": [],
    "collaborators": [],
    "model": "",
    "temperature": 0.2,
    "max_steps": 6,
    "router": False,
    "gate": {"enabled": False, "threshold": 0.7, "max_retries": 1},
    "approval": {"tools": []},
}

# A stage where the flow pauses and a person looks at the work so far before it moves on.
CHECK_DEFAULTS = {"name": "Approval check", "prompt": ""}

# Asking a person is rare by design: nothing asks unless a tool is ticked, and a run asks at most this often.
# A step that runs one tool directly, with no model deciding: its arguments are fixed text that can use the earlier steps' output.
TOOL_STEP_DEFAULTS = {"name": "Tool", "tool": "", "arguments": {}, "ask_first": False}
MAX_ARGUMENTS = 30

APPROVAL_DEFAULTS = {"max_requests": 3, "timeout_minutes": 15}
APPROVAL_REF = re.compile(r"^agent:[A-Za-z0-9_-]{1,40}$")


def _text(value, limit: int) -> str:
    return str(value or "").strip()[:limit]


def _number(value, default: float, low: float, high: float) -> float:
    try:
        return max(low, min(float(value), high))
    except (TypeError, ValueError):
        return default


def _agent(data: dict, node_id: str) -> dict:
    data = data if isinstance(data, dict) else {}
    clean = copy.deepcopy(AGENT_DEFAULTS)
    clean["name"] = _text(data.get("name"), 60) or node_id
    clean["role"] = _text(data.get("role"), 300)
    clean["instructions"] = _text(data.get("instructions"), 20000)
    clean["model"] = _text(data.get("model"), 200)
    clean["temperature"] = round(_number(data.get("temperature", 0.2), 0.2, 0, 1), 2)
    clean["max_steps"] = int(_number(data.get("max_steps", 6), 6, 1, 20))
    clean["router"] = bool(data.get("router"))
    tools = []
    for ref in data.get("tools") or []:
        ref = str(ref).strip()
        if not ref or ref in tools:
            continue
        if ref not in BUILTINS and not TOOL_REF.match(ref):
            raise BadRequest(f"{clean['name']}: unknown tool {ref!r}.")
        tools.append(ref)
    clean["tools"] = tools[:30]
    clean["collaborators"] = [str(item) for item in (data.get("collaborators") or []) if str(item).strip()][:10]
    gate = data.get("gate") if isinstance(data.get("gate"), dict) else {}
    clean["gate"] = {
        "enabled": bool(gate.get("enabled")),
        "threshold": round(_number(gate.get("threshold", 0.7), 0.7, 0, 1), 2),
        "max_retries": int(_number(gate.get("max_retries", 1), 1, 0, 3)),
    }
    approval = data.get("approval") if isinstance(data.get("approval"), dict) else {}
    asked: list[str] = []
    for ref in approval.get("tools") or []:
        ref = str(ref).strip()
        if not ref or ref in asked:
            continue
        if ref not in BUILTINS and not TOOL_REF.match(ref) and not APPROVAL_REF.match(ref):
            raise BadRequest(f"{clean['name']}: cannot ask first about unknown tool {ref!r}.")
        asked.append(ref)
    clean["approval"] = {"tools": asked[:30]}
    return clean


def _channels(raw) -> list[str]:
    if raw is None:
        return list(CHANNELS)
    if not isinstance(raw, list) or any(item not in CHANNELS for item in raw):
        raise BadRequest(f"Requests can come from {join_names([CHANNEL_NAMES[c] for c in CHANNELS])} only.")
    chosen = [channel for channel in CHANNELS if channel in raw]
    if not chosen:
        raise BadRequest("Turn on at least one way to send requests to this flow: UX, API or MCP.")
    return chosen


def accepted_channels(spec: dict) -> list[str]:
    """The ways a request may reach this flow. Flows saved before this setting accept all three."""
    for node in (spec or {}).get("nodes", []):
        if node.get("type") == "input" and isinstance(node.get("data"), dict) and node["data"].get("channels") is not None:
            return [channel for channel in CHANNELS if channel in node["data"]["channels"]]
    return list(CHANNELS)


def _check(raw) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    return {"name": _text(raw.get("name"), 60) or CHECK_DEFAULTS["name"], "prompt": _text(raw.get("prompt"), 500)}


def _tool_step(raw) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    ref = _text(raw.get("tool"), 200)
    name = _text(raw.get("name"), 60) or TOOL_STEP_DEFAULTS["name"]
    if not ref:
        raise BadRequest(f"{name}: choose the tool this step runs.")
    if ref not in BUILTINS and not TOOL_REF.match(ref):
        raise BadRequest(f"{name}: unknown tool {ref!r}.")
    if ref.startswith("mcp:") and "/" not in ref:
        raise BadRequest(f"{name}: choose one tool from the MCP server, not all of them.")
    arguments = {}
    for key, value in (raw.get("arguments") if isinstance(raw.get("arguments"), dict) else {}).items():
        key = _text(key, 60)
        if key and len(arguments) < MAX_ARGUMENTS:
            arguments[key] = str(value if value is not None else "")[:8000]
    return {"name": name, "tool": ref, "arguments": arguments, "ask_first": bool(raw.get("ask_first"))}


def policy(raw) -> dict:
    """How often a run may ask a person, and how long it waits for an answer."""
    raw = raw if isinstance(raw, dict) else {}
    return {
        "max_requests": int(_number(raw.get("max_requests", APPROVAL_DEFAULTS["max_requests"]), APPROVAL_DEFAULTS["max_requests"], 1, 20)),
        "timeout_minutes": int(_number(raw.get("timeout_minutes", APPROVAL_DEFAULTS["timeout_minutes"]), APPROVAL_DEFAULTS["timeout_minutes"], 1, 1440)),
    }


def normalise(spec) -> dict:
    """A checked copy of `spec` with defaults filled in. Raises BadRequest with the first problem found."""
    if not isinstance(spec, dict):
        raise BadRequest("A flow spec must be an object with nodes and edges.")
    nodes_in = spec.get("nodes")
    edges_in = spec.get("edges") or []
    if not isinstance(nodes_in, list) or not nodes_in:
        raise BadRequest("A flow needs nodes: one input, at least one agent, and one output.")
    if len(nodes_in) > MAX_NODES:
        raise BadRequest(f"A flow can have at most {MAX_NODES} nodes.")
    nodes, ids = [], set()
    for raw in nodes_in:
        if not isinstance(raw, dict):
            raise BadRequest("Each node must be an object.")
        node_id = str(raw.get("id") or "")
        kind = str(raw.get("type") or "")
        if not NODE_ID.match(node_id):
            raise BadRequest(f"Node id {node_id!r} must be 1 to 40 letters, digits, dashes or underscores.")
        if node_id in ids:
            raise BadRequest(f"Two nodes have the id {node_id!r}.")
        if kind not in NODE_TYPES:
            raise BadRequest(f"Node {node_id!r} has type {kind!r}; use input, agent, tool, approval or output.")
        ids.add(node_id)
        position = raw.get("position") if isinstance(raw.get("position"), dict) else {}
        node = {"id": node_id, "type": kind, "position": {"x": _number(position.get("x"), 0, -1e5, 1e5), "y": _number(position.get("y"), 0, -1e5, 1e5)}}
        if kind == "agent":
            node["data"] = _agent(raw.get("data"), node_id)
        elif kind == "approval":
            node["data"] = _check(raw.get("data"))
        elif kind == "tool":
            node["data"] = _tool_step(raw.get("data"))
        else:
            data = raw.get("data") if isinstance(raw.get("data"), dict) else {}
            node["data"] = {"label": _text(data.get("label"), 60) or ("Request" if kind == "input" else "Answer")}
            if kind == "input":
                node["data"]["channels"] = _channels(data.get("channels"))
        nodes.append(node)
    by_id = {node["id"]: node for node in nodes}
    inputs = [node for node in nodes if node["type"] == "input"]
    outputs = [node for node in nodes if node["type"] == "output"]
    agents = [node for node in nodes if node["type"] == "agent"]
    if len(inputs) != 1 or len(outputs) != 1:
        raise BadRequest("A flow needs exactly one input node and one output node.")
    if not agents:
        raise BadRequest("A flow needs at least one agent.")

    edges, seen = [], set()
    if not isinstance(edges_in, list):
        raise BadRequest("edges must be a list.")
    for raw in edges_in:
        if not isinstance(raw, dict):
            raise BadRequest("Each edge must be an object.")
        source, target = str(raw.get("source") or ""), str(raw.get("target") or "")
        if source not in by_id or target not in by_id:
            raise BadRequest(f"Edge {source!r} → {target!r} refers to a node that does not exist.")
        if source == target:
            raise BadRequest("An edge cannot connect a node to itself.")
        if by_id[target]["type"] == "input":
            raise BadRequest("Nothing can connect into the input node.")
        if by_id[source]["type"] == "output":
            raise BadRequest("The output node cannot connect onward.")
        if (source, target) in seen:
            continue
        seen.add((source, target))
        edges.append({"id": _text(raw.get("id"), 80) or f"{source}->{target}", "source": source, "target": target, "label": _text(raw.get("label"), 60)})

    _check_acyclic(nodes, edges)
    incoming = {node["id"]: [e for e in edges if e["target"] == node["id"]] for node in nodes}
    outgoing = {node["id"]: [e for e in edges if e["source"] == node["id"]] for node in nodes}
    helpers = {c for agent in agents for c in agent["data"]["collaborators"]}

    for agent in agents:
        data, node_id = agent["data"], agent["id"]
        for other in data["collaborators"]:
            if other == node_id:
                raise BadRequest(f"{data['name']} cannot list itself as a collaborator.")
            if other not in by_id or by_id[other]["type"] != "agent":
                raise BadRequest(f"{data['name']}: collaborator {other!r} is not an agent in this flow.")
        wired = incoming[node_id] or outgoing[node_id]
        if not wired and node_id not in helpers:
            raise BadRequest(f"{data['name']} is not connected. Connect it, or make it a collaborator of another agent.")
        if wired and not incoming[node_id]:
            raise BadRequest(f"{data['name']} has outgoing connections but nothing feeds it. Connect it from the input or another agent.")
        if wired and not outgoing[node_id]:
            raise BadRequest(f"{data['name']} does not lead anywhere. Connect it to another agent or the output.")
        if data["router"]:
            labels = [edge["label"] for edge in outgoing[node_id]]
            if len(labels) < 2:
                raise BadRequest(f"{data['name']} is a router, so it needs at least two outgoing connections.")
            if any(not label for label in labels) or len(set(label.lower() for label in labels)) != len(labels):
                raise BadRequest(f"{data['name']} is a router: give each outgoing connection a different label, such as billing or technical.")

    for check in (node for node in nodes if node["type"] in ("approval", "tool")):
        name = check["data"]["name"]
        if not incoming[check["id"]] or not outgoing[check["id"]]:
            raise BadRequest(f"{name} sits between steps: connect something into it and connect it onward.")

    if not _reaches(inputs[0]["id"], outputs[0]["id"], edges):
        raise BadRequest("The input does not lead to the output. Connect the agents in between.")
    return {"goal": _text(spec.get("goal"), 4000), "nodes": nodes, "edges": edges, "approval_policy": policy(spec.get("approval_policy"))}


def _check_acyclic(nodes: list[dict], edges: list[dict]) -> None:
    state: dict[str, int] = {}
    graph: dict[str, list[str]] = {node["id"]: [] for node in nodes}
    for edge in edges:
        graph[edge["source"]].append(edge["target"])

    def visit(node_id: str) -> None:
        state[node_id] = 1
        for nxt in graph[node_id]:
            if state.get(nxt) == 1:
                raise BadRequest("The flow has a loop. Flows run forwards; use a judge gate on an agent to retry it instead.")
            if not state.get(nxt):
                visit(nxt)
        state[node_id] = 2

    for node in nodes:
        if not state.get(node["id"]):
            visit(node["id"])


def _reaches(start: str, goal: str, edges: list[dict]) -> bool:
    frontier, seen = [start], {start}
    while frontier:
        current = frontier.pop()
        if current == goal:
            return True
        for edge in edges:
            if edge["source"] == current and edge["target"] not in seen:
                seen.add(edge["target"])
                frontier.append(edge["target"])
    return False


def order(spec: dict) -> list[str]:
    """Node ids in an order where every node comes after the nodes that feed it."""
    indegree = {node["id"]: 0 for node in spec["nodes"]}
    for edge in spec["edges"]:
        indegree[edge["target"]] += 1
    ready = [node_id for node_id, degree in indegree.items() if degree == 0]
    result = []
    while ready:
        current = ready.pop(0)
        result.append(current)
        for edge in spec["edges"]:
            if edge["source"] == current:
                indegree[edge["target"]] -= 1
                if indegree[edge["target"]] == 0:
                    ready.append(edge["target"])
    return result


def layout(spec: dict) -> dict:
    """Place nodes left to right by depth, helpers below the agent that consults them."""
    spec = copy.deepcopy(spec)
    depth = {node["id"]: 0 for node in spec["nodes"]}
    for node_id in order(spec):
        for edge in spec["edges"]:
            if edge["source"] == node_id:
                depth[edge["target"]] = max(depth[edge["target"]], depth[node_id] + 1)
    wired = {e["source"] for e in spec["edges"]} | {e["target"] for e in spec["edges"]}
    columns: dict[int, list[dict]] = {}
    for node in spec["nodes"]:
        if node["id"] in wired:
            columns.setdefault(depth[node["id"]], []).append(node)
    for column, members in columns.items():
        top = -(len(members) - 1) * 80
        for index, node in enumerate(members):
            node["position"] = {"x": column * 300, "y": top + index * 160}
    placed = {node["id"]: node for node in spec["nodes"] if node["id"] in wired}
    below: dict[str, int] = {}
    for node in spec["nodes"]:
        if node["id"] in wired:
            continue
        owner = next((n for n in spec["nodes"] if n["type"] == "agent" and node["id"] in n["data"]["collaborators"] and n["id"] in placed), None)
        base = owner["position"] if owner else {"x": 0, "y": 0}
        count = below.get(owner["id"] if owner else "", 0)
        below[owner["id"] if owner else ""] = count + 1
        node["position"] = {"x": base["x"] + count * 240 - 120, "y": base["y"] + 220 + (count // 3) * 160}
    return spec


def agent_nodes(spec: dict) -> list[dict]:
    return [node for node in spec["nodes"] if node["type"] == "agent"]


def tool_refs(spec: dict) -> set[str]:
    refs = {ref for node in agent_nodes(spec) for ref in node["data"]["tools"]}
    return refs | {node["data"]["tool"] for node in spec["nodes"] if node["type"] == "tool"}


def asks_first(spec: dict) -> bool:
    return any(node["data"].get("approval", {}).get("tools") for node in agent_nodes(spec)) or any(
        node["data"].get("ask_first") for node in spec["nodes"] if node["type"] == "tool")
