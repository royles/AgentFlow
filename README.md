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

## Setup

Requirements:

- Python 3.11 or newer. Install runs into the current interpreter; no virtualenv is created.
- Node.js 20.19+ or 22.12+ and npm, only if you change the UI. The built UI (`frontend/dist`) is committed.
- Optional: AWS credentials for Bedrock, or an OpenAI-compatible endpoint, for the models that agents use.

## Install

From the project folder:

```bash
python3 scripts/install.py
```

This installs `requirements.txt` into the current Python. On Cloudera AI, the **Install Dependencies** job does the same.

`start.py` also installs `requirements.txt` into the interpreter it runs in if a module is missing. If you see `ModuleNotFoundError: No module named 'uvicorn'` in a notebook or session, that session's Python has no dependencies. Run `python3 scripts/install.py` (or `%pip install -r requirements.txt`) in that same session, then restart it.

## Configure

Copy the example and fill in what you need:

```bash
cp .env.example .env
```

`start.py` reads settings from the process environment, not from `.env`, so export them before you start:

```bash
set -a; . ./.env; set +a
```

The settings that matter most:

| Variable | Purpose |
| --- | --- |
| `AGENTFLOW_ADMIN_PASSWORD` | Password for the first admin, created on the first start. Blank prints a generated one to the log once. |
| `AGENTFLOW_AUTH` | `on` (default). `off` disables sign-in; local development only. |
| `AGENTFLOW_DATA_DIR` | Where the SQLite database and model settings are kept. Default `data/`. |
| `AWS_REGION`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | Bedrock. Leave the keys blank to use an instance or runtime role. |
| `OPENAI_BASE_URL`, `OPENAI_API_KEY` | An OpenAI-compatible endpoint, such as Cloudera AI Inference. |

Do not commit `.env`; it is in `.gitignore`.

## Run

```bash
export CDSW_APP_PORT=8090
python3 start.py
```

The app listens only on `127.0.0.1:$CDSW_APP_PORT` and serves:

- the UI at `http://127.0.0.1:8090/`
- the REST API, with docs at `/docs`
- the MCP endpoint at `/mcp`

Check it is up with `curl -s 127.0.0.1:8090/api/health`. Then sign in as `admin` with your admin password, go to **Models** and choose a model for agents and for the judge, and create a flow from a template or by describing one.

### Developing the UI

Run the API first (above), then in a second terminal:

```bash
cd frontend
npm install
CDSW_APP_PORT=5173 AGENTFLOW_API_URL=http://127.0.0.1:8090 npm run dev
```

Open `http://127.0.0.1:5173/`. The dev server proxies `/api`, `/mcp` and the OAuth routes to the API. When you are done, rebuild the committed UI:

```bash
cd frontend && npm run build
```

## Cloudera AI

1. Create a project from this repository. `.project-metadata.yaml` declares the environment variables, the **Install Dependencies** job (`scripts/install.py`) and the application (`start.py`, 2 CPU, 4 GB).
2. In the project settings, set the variables you need, at least `AGENTFLOW_ADMIN_PASSWORD`, and any AWS or OpenAI settings. Leave `CDSW_APP_PORT` to the platform.
3. Open the application from the Applications page and sign in. Find the generated admin password in the application log only if you left `AGENTFLOW_ADMIN_PASSWORD` blank.
4. Choose models on **Models**, as above.

Runs and judgements that a restart interrupts are marked failed on the next start, so you can run them again. Use a single application instance per data directory. If you run a second instance on shared data, set `AGENTFLOW_SCHEDULER=off` on it so scheduled flows run once.

## Tools

The **Tools** page is one catalog of everything an agent or a flow can use: built-in tools, your own custom tools, MCP servers and other flows. Open any tool to see what it takes, how it works step by step, its code (built-ins) or definition (custom), the flows that use it, and to try it.

**Custom tools** are definitions, not code, so anyone can make one safely. Choose a kind, declare typed inputs, and use `{input_name}` to place them:

- **Call a web service**: method, address, query, JSON body and secret headers; return the reply or one value from it (`results.0.title`). Inputs can fill the path and query, never the host. Private addresses are refused, redirects are not followed, header values are never shown or exported.
- **Ask the model**: a fixed task with the inputs filled in, for focused sub-tasks such as classify or summarise.
- **Calculate**: a formula over number inputs, using the same safe evaluator as the calculator.
- **Fill in text**: build a message, query or document from the inputs.

The editor explains the tool live and has a **Run a test** bench. Tools are private or shared like flows. A tool used by a flow cannot be deleted.

Agents pick tools in the designer as before (`custom:<id>`). A **Tool step** (the Tool button on the canvas) runs one tool directly, with no model deciding: arguments are text that can use `{{input}}` (the previous step's output), `{{request}}` and `{{input.field}}` for one field of JSON output. If it fails, the run stops and says why. A tool step can be set to ask first. Exports include the custom tools a flow uses (without header values).

## Approvals

There are two ways to put a person in the loop, both set up in the Designer.

- **Approval check** (toolbar button): a stage you place between steps. The flow pauses there, shows the work from the step before, and the person can accept it, edit it and accept, send it back with a comment (the work is revised and shown again, at most twice) or reject it. A rejected or unanswered check stops that branch; if other branches reach the output they carry on and the answer notes what was left out, otherwise the run ends with a statement of what was prepared and what is still to do.
- **Ask first** (agent panel, under its tools): the person is asked before a particular tool runs.

Use either sparingly. With Ask first, the person running the flow is asked before the tool runs. Use it sparingly: reading is never gated, and each flow has a budget (**Approvals** in the flow panel, default 3 requests and 15 minutes) so a run cannot be trapped in questions.

| Answer | Effect |
| --- | --- |
| Accept | Do it, this once. |
| Review | Send a comment (and optionally edit the arguments); the agent revises and asks again, at most twice. |
| Always accept | Accept and remember: for that exact action, or for the tool. A judge-model check confirms later calls are in the same context. Grants expire (30 days by default) and are listed on **Approvals > Permissions**. |
| Reject | Not done. The agent looks for another way; after two refusals, or when the budget runs out, it stops and returns what it has with a short statement of what is still to do. The run is marked **partial**. |

No answer counts as no. A paused run keeps no worker busy. Pending approvals do not survive a restart: they expire and the run finishes as partial.

Over the API a run returns `status: "waiting"` with `pending_approvals`; answer with `POST /api/approvals/{id}/decision` or the MCP tool `decide_approval`.

### Notifications

On **Notifications** each person chooses how to be told: a browser or desktop notification (while AgentFlow is open), email, Slack, or SMS/WhatsApp. Addresses are verified with a code before use. Messages go out after a short delay (default one minute), with one reminder at half the waiting time, and one note if a request runs out. Only runs started from the app or a schedule notify; API and MCP callers see the request in the response (opt in on the page to be messaged anyway). Replies must be the single word (`accept`, `review <what to change>`, `always`, `reject`); anything else is not acted on, and the sender must be the verified address.

An admin sets delivery on the same page (or with `AGENTFLOW_*` variables; see `.env.example`). Secrets are stored in the data directory and never shown again.

- **Email**: an SMTP account to send, and an IMAP mailbox to read replies. Replies are matched by a signed reference in the subject.
- **Slack**: create an app with Socket Mode on; bot scopes `chat:write`, `im:write`, `im:history`; subscribe to the `message.im` event; turn on Interactivity. Enter the bot token (`xoxb-`) and an app-level token (`xapp-`, scope `connections:write`). Each person adds their Slack member ID (profile, three dots, Copy member ID).
- **SMS/WhatsApp**: a Twilio account and number (and a WhatsApp sender). Replies are read by polling; set `AGENTFLOW_PUBLIC_URL` to also accept Twilio's signed webhook at `/api/notify/twilio`. WhatsApp free-form messages only reach people who wrote to the number in the last 24 hours. `STOP` turns the channel off.

## Who can send a request

Each flow's **Request** (input) node has four ticks: **UX** (the web app chat), **API** (REST with an API token), **MCP** (MCP clients) and **Schedule** (runs set up on the Schedules page). Only the ticked ways can start a run; anything else is refused with a plain message, and no conversation, run or schedule is created for it. The flow's MCP entry is hidden from `list_flows` when MCP is off, and `describe_flow` says where requests may come from. A flow must keep at least one way on. Flows that call other flows are not requests and are not affected. Changing the ticks is a version change ("Requests now accepted from MCP.").

## Calling flows

The **API & MCP** page makes tokens and shows ready-to-paste snippets.

REST, waiting for the answer:

```bash
curl -s -X POST "$URL/api/flows/<flow>/runs" -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{"input": "…", "wait": true}'
```

Without `wait`, poll `GET /api/runs/{id}`. Pass `conversation_id` to continue a chat.

MCP (`$URL/mcp`, Streamable HTTP, bearer token or OAuth): `list_flows`, `describe_flow`, `run_flow`, `get_run`, `rate_run`, `decide_approval`.

## Working with other Flow services

AgentFlow stands alone; nothing here needs another app. To let a registry such as [IntelligentFlow](https://github.com/royles/IntelligentFlow) find it and connect it to DocFlow, ChartFlow and AgentFlow:

- `GET /.well-known/flow-service.json` (public, no secrets) describes what AgentFlow offers over MCP, what it needs and the routes that configure it.
- With `AGENTFLOW_HUB_URL`, `AGENTFLOW_HUB_KEY` (the hub's announce key) and `AGENTFLOW_PUBLIC_URL` set, AgentFlow announces itself to the hub at startup. Leave them blank to add it in the hub by hand.
- The hub can share the list of other services with AgentFlow (`PUT /api/peers`, admin only). Anyone signed in can read it with `GET /api/peers`, and agents with the MCP tool `list_peers`. The list holds names, URLs, MCP URLs and capabilities, never tokens, and is empty until a hub shares it.

### Stopping

Press **Stop** (or `Esc`) in a chat, **Stop** on a run, or **Stop all running** on the Runs page. Stopping takes effect at once, even in the middle of a model call or a tool; a queued run never starts and a run waiting for an answer is closed. The work finished so far stays in the trace and the run ends as `cancelled`. An action a tool had already started is not undone. Over REST use `POST /api/runs/{id}/cancel`, `POST /api/conversations/{id}/cancel` or `POST /api/runs/cancel` (optionally `{"flow_id": …}`); over MCP use `cancel_run`.

## Security

- Sign-in with sessions and CSRF protection for the UI; bearer tokens scoped to the API or MCP; OAuth for MCP clients; optional trusted proxy header for SSO.
- Roles: `admin`, `ux`, `api`, `mcp`. Flows, schedules and MCP servers are private to their owner or public; admins see everything.
- `http_fetch` cannot reach private or loopback addresses unless `AGENTFLOW_ALLOW_PRIVATE_URLS` is on. MCP servers are registered by admins, so any address they give is used, including services in the same Cloudera AI workspace. MCP header values are stored server side and never returned or exported.

## Tests

```bash
python3 -m unittest discover -s tests -t .
```

The tests use a fake OpenAI-compatible server with tool calls, so no model or network is needed.
