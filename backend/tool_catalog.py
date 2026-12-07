"""The tool catalog: every tool an agent or a tool step can use, in one place, with how each one works.

Four kinds sit side by side: built in (shipped with AgentFlow), custom (made on the Tools page), MCP (served by a registered
server) and flows (another flow used as a tool). `entries()` lists them; `detail()` explains one: what it takes, its logic in
plain steps, the code for built-ins, the definition for custom tools, and which flows use it.
"""

import inspect

from backend import approvals, custom_tools, flows, mcp_servers
from backend.builtin_tools import BUILTINS, Tool
from backend.errors import BadRequest, NotFound

LOGIC = {
    "calculator": [
        "Takes an expression of 1 to 500 characters.",
        "Parses it into a syntax tree. It is never run as code.",
        "Accepts only numbers, + - * / // % **, brackets, pi, e and the functions sqrt, log, log10, exp, sin, cos, tan, abs, round, min, max, floor and ceil. Exponents above 1000 are refused.",
        "Returns the expression and its value, or an error saying what is not allowed.",
    ],
    "current_time": [
        "Takes an IANA time zone name such as Europe/London (default UTC).",
        "Reads the clock of the machine AgentFlow runs on and converts it to that zone.",
        "Returns the zone, the time in ISO format and the weekday, or an error for an unknown zone.",
    ],
    "http_fetch": [
        "Takes an http or https address. A bare host name gets https:// in front. Addresses with a user name or password are refused.",
        "Checks that the host is on the public internet before every request and every redirect (up to 5), so private network and cloud metadata addresses are never reached.",
        "Downloads up to 2 MB of text, HTML, JSON or XML. Other kinds of file are refused.",
        "For web pages, removes scripts, menus and markup and keeps the title and readable text.",
        "Returns the final address, status, title and up to 20,000 characters of text.",
    ],
    "notes_write": [
        "Takes a key (up to 80 characters) and a value (up to 8,000).",
        "Saves them on the run's shared notes, which every agent in this run can read. Notes end with the run.",
    ],
    "notes_read": [
        "Takes an optional key.",
        "With a key, returns that note. Without one, returns all notes shared so far in this run.",
    ],
}
FLOW_INPUT = {"type": "object", "properties": {"input": {"type": "string"}}, "required": ["input"]}


def _shape(tool: Tool, kind: str, **extra) -> dict:
    return {
        "ref": tool.ref, "name": tool.name, "title": tool.title or tool.name, "kind": kind, "description": tool.description,
        "parameters": tool.parameters, "impact": approvals.impact_of(tool), **extra,
    }


def _usage() -> dict[str, list[dict]]:
    """Tool reference -> the flows (visible to the caller) that use it."""
    found: dict[str, dict[str, dict]] = {}
    for item in flows.list_flows():
        spec = flows.get_flow(item["id"])["spec"]
        refs = set()
        for node in spec["nodes"]:
            data = node.get("data") or {}
            if node["type"] == "agent":
                refs.update(data.get("tools") or [])
            elif node["type"] == "tool" and data.get("tool"):
                refs.add(data["tool"])
        for ref in refs:
            for key in {ref, ref.split("/", 1)[0]}:
                found.setdefault(key, {})[item["id"]] = {"id": item["id"], "name": item["name"]}
    return {key: list(value.values()) for key, value in found.items()}


def entries() -> list[dict]:
    usage = _usage()
    items = [_shape(tool, "builtin", used_by=len(usage.get(tool.ref, []))) for tool in BUILTINS.values()]
    for row in custom_tools.list_tools():
        tool = custom_tools.as_tool(row["id"])
        items.append(_shape(tool, "custom", id=row["id"], subtype=row["kind"], subtype_name=row["kind_name"], owner=row["owner"], visibility=row["visibility"],
                            can_edit=row["can_edit"], used_by=len(usage.get(tool.ref, [])), inputs=len(row["params"])))
    for server in mcp_servers.list_servers():
        if server["enabled"]:
            items.append({
                "ref": f"mcp:{server['id']}", "name": server["name"], "title": server["name"], "kind": "mcp", "impact": "external", "id": server["id"],
                "description": f"Every tool offered by the MCP server {server['name']}. Open it to see them one by one.", "parameters": {},
                "used_by": len(usage.get(f"mcp:{server['id']}", [])),
            })
    for item in flows.list_flows():
        ref = f"flow:{item['id']}"
        items.append({
            "ref": ref, "name": item["name"], "title": item["name"], "kind": "flow", "impact": "flow", "id": item["id"],
            "description": item["description"] or f"Runs the flow {item['name']} on the request it is sent.",
            "parameters": FLOW_INPUT, "used_by": len(usage.get(ref, [])),
        })
    return items


def _flow_steps(flow: dict) -> list[str]:
    agents = ", ".join(flow["agents"]) or "no agents"
    return [
        "Takes the text of a request.",
        f"Runs the flow \"{flow['name']}\" on it as a separate run, whose agents are: {agents}.",
        "Returns the flow's final answer. Flows can call other flows up to three levels deep.",
        "The run appears in the trace of the step that called it.",
    ]


def detail(ref: str) -> dict:
    ref = str(ref or "").strip()
    used_by = _usage().get(ref, [])
    if ref in BUILTINS:
        tool = BUILTINS[ref]
        return {**_shape(tool, "builtin"), "steps": LOGIC.get(ref, []), "code": inspect.getsource(tool.run), "used_by": used_by,
                "can_try": ref not in ("notes_write", "notes_read")}
    if ref.startswith("custom:"):
        defn = custom_tools.get(ref[7:])
        tool = custom_tools.as_tool(defn["id"])
        return {**_shape(tool, "custom", id=defn["id"], subtype=defn["kind"], subtype_name=defn["kind_name"], owner=defn["owner"],
                         visibility=defn["visibility"], can_edit=defn["can_edit"]),
                "definition": defn, "steps": custom_tools.explain(defn), "used_by": used_by, "can_try": True}
    if ref.startswith("flow:"):
        flow = flows.get_flow(ref[5:])
        return {"ref": ref, "name": flow["name"], "title": flow["name"], "kind": "flow", "impact": "flow", "id": flow["id"],
                "description": flow["description"] or flow["goal"], "parameters": FLOW_INPUT, "steps": _flow_steps(flow), "used_by": used_by, "can_try": False}
    if ref.startswith("mcp:"):
        server_id, _, only = ref[4:].partition("/")
        server = mcp_servers.get(server_id)
        shown = [item for item in mcp_servers.list_tools(server_id) if not only or item["name"] == only]
        if only and not shown:
            raise NotFound(f"{server['name']} has no tool called {only}.")
        tools = [{"ref": f"mcp:{server_id}/{item['name']}", "name": item["name"], "title": item["title"], "description": item["description"],
                  "parameters": item["parameters"], "annotations": item["annotations"]} for item in shown]
        steps = [
            f"Runs on the MCP server {server['name']} at {server['url']}. Its logic is not visible here, only what it takes and offers.",
            "AgentFlow sends the arguments, waits up to two minutes, and returns the server's text reply.",
            "Header values for the server are kept secret and never shown.",
        ]
        return {"ref": ref, "name": only or server["name"], "title": tools[0]["title"] if only else server["name"], "kind": "mcp", "impact": "external",
                "id": server_id, "description": tools[0]["description"] if only else f"Every tool offered by {server['name']}.",
                "parameters": tools[0]["parameters"] if only else {}, "steps": steps, "tools": tools, "server": server, "used_by": used_by, "can_try": False}
    raise NotFound("No such tool.")


def try_builtin(ref: str, arguments: dict) -> dict:
    if ref not in BUILTINS or ref in ("notes_write", "notes_read"):
        raise BadRequest("This tool cannot be tried on its own.")
    result = str(BUILTINS[ref].run(arguments if isinstance(arguments, dict) else {}, None))
    return {"ok": not result.startswith("Error:"), "result": result[:20_000]}


def where_used(ref: str) -> list[str]:
    return [item["name"] for item in _usage().get(ref, [])]
