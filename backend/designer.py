"""Draft a flow from a plain-language description.

The agent model is given the flow format, the patterns to choose from and the
tools available, and asked for a spec. The reply is checked by the same rules as
a saved flow; if it fails them, the model gets one more try with the error.
Nothing is saved: the draft opens in the designer for the person to review.
"""

from backend import builtin_tools, flowspec, mcp_servers, model_settings, models
from backend.errors import BadRequest

_PROMPT = """You design multi-agent workflows ("flows"). Design one for this request:

<request>
{description}
</request>

A flow is JSON with a goal, nodes and edges:
{{"name": "short name", "description": "one sentence", "goal": "what the flow must achieve for the user",
  "nodes": [
    {{"id": "input", "type": "input"}},
    {{"id": "researcher", "type": "agent", "data": {{"name": "Researcher", "role": "one line", "instructions": "what this agent does and how",
       "tools": ["http_fetch"], "collaborators": [], "router": false, "gate": {{"enabled": false, "threshold": 0.7, "max_retries": 1}}}}}},
    {{"id": "output", "type": "output"}}
  ],
  "edges": [{{"source": "input", "target": "researcher", "label": ""}}, {{"source": "researcher", "target": "output", "label": ""}}]}}

Rules:
- Exactly one input and one output node. No loops. Every agent is connected, or is a collaborator of another agent.
- Several edges out of one agent run in parallel; an agent with several edges in waits for all of them.
- A router agent ("router": true) picks one outgoing edge by its label; give each of its edges a short distinct label.
- "collaborators" lists ids of helper agents this agent can consult as tools; helpers have no edges.
- Turn on the gate for an agent whose output must meet a quality bar before moving on.
- Use the fewest agents that do the job well (usually 1 to 5). Give each a clear, distinct role.
- Tools must come from this list: {tools}

Reply with the JSON object only."""


def _tool_list() -> str:
    refs = [f"{tool.ref} ({tool.description})" for tool in builtin_tools.BUILTINS.values()]
    for server in mcp_servers.list_servers():
        if server["enabled"]:
            refs.append(f"mcp:{server['id']} (all tools of the MCP server {server['name']})")
    return "; ".join(refs)


def draft(description: str) -> dict:
    description = str(description or "").strip()
    if len(description) < 10:
        raise BadRequest("Describe what the flow should do in a sentence or two.")
    cfg = model_settings.load()
    if not models.configured(cfg):
        raise BadRequest("Drafting needs an agent model. Start from a template instead, or set a model on the Models page.")
    prompt = _PROMPT.format(description=description[:4000], tools=_tool_list())
    error = ""
    for _ in range(2):
        text = models.generate(cfg, prompt + (f"\n\nYour previous reply was rejected: {error}. Fix it." if error else ""))
        try:
            data = models.parse_json(text)
            spec = flowspec.layout(flowspec.normalise(data))
        except BadRequest as exc:
            error = str(exc)
            continue
        return {
            "name": " ".join(str(data.get("name") or "New flow").split())[:80],
            "description": str(data.get("description") or "").strip()[:1000],
            "goal": spec["goal"],
            "spec": spec,
        }
    raise BadRequest(f"The model could not draft a valid flow: {error}")
