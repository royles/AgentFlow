# AgentFlow

Design teams of agents as flows, then chat with them, call them over REST or MCP, and run them on a schedule. A judge scores every agent's work and the final answer against the flow's goal and the original request, so you can see whether the agents are working toward the goal with the right intent.

AgentFlow is one Python process that serves the React UI, the REST API (`/api`, docs at `/docs`) and a Streamable HTTP MCP endpoint (`/mcp`) on `127.0.0.1:$CDSW_APP_PORT`.

## Concepts

- **Flow**: a goal plus a graph from a request to an answer. Requests come from chat, the API, MCP or a schedule.
- **Agent**: a name, role, instructions, tools and an optional model. The judge checks it stays in its role.
- **Connections** pass an agent's output on. Several outgoing connections run in parallel; a node with several incoming connections waits for all of them.
- **Routers** pick one labelled outgoing connection and skip the others.
- **Collaborators** are agents another agent consults as tools (`ask_<name>`), such as a supervisor asking specialists.
- **Tools**: built in (calculator, current time, web page reader, shared notes), any tool from a registered MCP server, or another flow.
- **Judge gates** score an agent's work before it is passed on and send it back with feedback when it falls short.
- **Judgements**: each step is scored for goal alignment, intent fidelity, role adherence and quality; each run for fulfilling the request, intent fidelity and goal alignment. The Quality page aggregates them with user thumbs.

Start from a template, describe a flow and let the LLM draft it, or start empty.

## Versions, undo and redo

- Changing agents, tools, connections, routing, gates or the goal saves a new version. Moving nodes, the name, the description and sharing do not.
- Each version records its author, time, an optional note ("What changed?" beside Save) and a plain-language list of changes, such as `Writer: added tool calculator.`
- Every run records the flow version it used. The History tab in the designer shows runs, judge score, pass rate and thumbs per version, so you can see whether a change helped.
- In History you can view any version on the canvas (read only), compare it with the current one, and restore it. Restoring makes a new version; history is never rewritten.
- The designer has undo and redo (Ctrl/Cmd+Z, Ctrl/Cmd+Shift+Z or Ctrl+Y, and the header buttons). A drag or a burst of typing is one step, and undo history survives saving.

## Moving flows between instances

Export from the designer (header **Export**, or History, with or without history). Import on **New flow**, which previews the flow before anything changes.

The file is `<name>.agentflow.json`:

```json
{
  "format": "agentflow.flow",
  "format_version": 1,
  "exported_at": "2026-12-04T16:40:00+00:00",
  "source": {"app": "AgentFlow", "flow_id": "flow_…", "version": 7, "owner": "alice"},
  "flow": {"name": "…", "description": "…", "goal": "…", "spec": {"nodes": [], "edges": []}},
  "history": [{"version": 1, "name": "…", "goal": "…", "spec": {}, "note": "…", "changes": [], "author": "alice", "created_at": 0}],
  "dependencies": {
    "flows": [{"id": "flow_…", "name": "…", "goal": "…", "spec": {}}],
    "mcp_servers": [{"id": "…", "name": "Weather", "url": "https://…/mcp", "header_names": ["Authorization"]}]
  },
  "warnings": []
}
```

- `history` is optional, oldest first. On import it is replayed, so the flow arrives with the same version numbers and notes, prefixed with the original author and date.
- Flows used as tools travel in `dependencies.flows`. An identical flow (same goal and behaviour) on the target is reused; otherwise it is created.
- MCP servers are referenced by name and URL. **Header values, such as API keys, are never exported**, only their names. On import each server is matched by id, then URL, then name, or chosen explicitly (`mcp_map`). Tools from unmatched servers are refused unless you choose to leave them out (`"missing_tools": "drop"`, or map the server to `""`).
- A clashing name gets ` (2)`. Limits: 5 MB, 20 dependencies, 200 versions.

API: `GET /api/flows/{id}/export?history=true`, `POST /api/flows/import/preview` and `POST /api/flows/import` with `{"document": …, "mcp_map": {}, "missing_tools": "error", "name": "", "history": true, "visibility": "private"}`.

## Running on Cloudera AI

1. Create a project from this repository. The **Install** job (`scripts/install.py`) installs `requirements.txt` into the project runtime; no virtualenv is created. `cdsw-build.sh` does the same for engine builds.
2. Create an application with script `start.py` (the `.project-metadata.yaml` does this for AMP-style deployment). It serves everything on `127.0.0.1:$CDSW_APP_PORT`.
3. Set environment variables in the project settings; `.env.example` lists them all. Set `AGENTFLOW_ADMIN_PASSWORD`, or read the generated one from the application log on first start.
4. Choose models on the **Models** page: AWS Bedrock (Converse) or any OpenAI-compatible endpoint, including Cloudera AI Inference. The judge can use a different model from the agents.

Data lives in SQLite under `AGENTFLOW_DATA_DIR` (default `data/`). Runs execute in a worker pool inside the application (`AGENTFLOW_RUN_WORKERS`), and the scheduler runs in the same process.

For local development: `cd frontend && npm install && npm run build`, then `CDSW_APP_PORT=8090 python3 start.py`. `npm run dev` serves Vite on `127.0.0.1:$CDSW_APP_PORT` and proxies to `AGENTFLOW_API_URL`.

## Calling flows

The **API & MCP** page makes tokens and shows ready-to-paste snippets.

REST, waiting for the answer:

```bash
curl -s -X POST "$URL/api/flows/<flow>/runs" -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{"input": "…", "wait": true}'
```

Without `wait`, poll `GET /api/runs/{id}`. Pass `conversation_id` to continue a chat.

MCP (`$URL/mcp`, Streamable HTTP, bearer token or OAuth): `list_flows`, `describe_flow`, `run_flow`, `get_run`, `rate_run`.

## Security

- Sign-in with sessions and CSRF protection for the UI; bearer tokens scoped to the API or MCP; OAuth for MCP clients; optional trusted proxy header for SSO.
- Roles: `admin`, `ux`, `api`, `mcp`. Flows, schedules and MCP servers are private to their owner or public; admins see everything.
- `http_fetch` and MCP servers cannot reach private or loopback addresses unless `AGENTFLOW_ALLOW_PRIVATE_URLS` is on. MCP header values are stored server side and never returned or exported.

## Tests

```bash
python3 -m unittest discover -s tests -t .
```

The tests use a fake OpenAI-compatible server with tool calls, so no model or network is needed.
