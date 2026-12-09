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

## Run on Cloudera AI

1. Create a project from this repository. `.project-metadata.yaml` declares the environment variables, the **Install Dependencies** job (`scripts/install.py`) and the application (`start.py`, 2 CPU, 4 GB).
2. In the project settings, set the variables you need, at least `AGENTFLOW_ADMIN_PASSWORD`, and any AWS or OpenAI settings. Leave `CDSW_APP_PORT` to the platform.
3. Open the application from the Applications page and sign in. Find the generated admin password in the application log only if you left `AGENTFLOW_ADMIN_PASSWORD` blank.
4. Choose models on **Models**, as above.

Each run may work for `AGENTFLOW_RUN_TIMEOUT_MINUTES` (default 30; time waiting for a person is not counted) and then fails with that reason. New runs are refused with HTTP 429 and `Retry-After` while `AGENTFLOW_MAX_QUEUED_RUNS` runs (default 100) are waiting for a worker, or while the caller already has `AGENTFLOW_MAX_ACTIVE_RUNS_PER_USER` runs (default 20) going. Request bodies are limited to `AGENTFLOW_MAX_BODY_MB` (default 10).

Runs and judgements that a restart interrupts are marked failed on the next start, so you can run them again. Use a single application instance per data directory. If you run a second instance on shared data, set `AGENTFLOW_SCHEDULER=off` on it so scheduled flows run once.

## Scaling

A run spends almost all its time waiting for the model and for tools, not using the CPU, so the number of runs at once is not tied to the number of cores. Each run is a thread; agents in parallel branches get their own threads.

| Variable | Default | What it controls |
| --- | --- | --- |
| `AGENTFLOW_RUN_WORKERS` | 16 | Runs working at once. More wait as `queued`. A run waiting for a person gives its place up. |
| `AGENTFLOW_MODEL_CONCURRENCY` | 0 (no limit) | Calls in flight to one model, shared by all runs and the judge. Set it to what the provider's quota allows, so runs wait their turn instead of failing on throttling (HTTP 429). |
| `AGENTFLOW_JUDGE_WORKERS` | same as run workers | Judgements made at once. |
| `AGENTFLOW_RUN_THREADS` | 8 × run workers, at least 64 | Threads for runs, including runs waiting for a person. |
| `AGENTFLOW_HTTP_THREADS` | 200 | Threads for page and API requests. Callers waiting on a run (`"wait": true`, MCP `run_flow`) do not use one. |

Measured with `scripts/benchmark.py`: a fan-out flow (two agents with tools, then a writer, 9 model calls per run with the judge on) against a fake model that takes 2 seconds per call, 400 runs started at once, in one process.

| Run workers | Runs per minute | Typical run (start to finish) | Peak model calls | Memory | CPU cores busy |
| --- | --- | --- | --- | --- | --- |
| 4 (200 runs) | 39 | 157 s, mostly queued | 12 | 140 MB | under 0.1 |
| 16 | 157 | 78 s | 48 | 160 MB | 0.16 |
| 64 | 550 | 23 s | 192 | 220 MB | 0.64 |
| 128 | 904 | 11 s | 380 | 270 MB | 1.6 |

The CPU figures include the fake model, which runs in the same process. On the default 2 CPU, 4 GB application, 64 run workers leave plenty of room. Past about 128 the CPU becomes the limit. In practice the model provider's quota is usually reached first: with a fake provider that refused more than 40 calls at once, 157 of 200 runs failed at 64 workers with no limit, and none failed with `AGENTFLOW_MODEL_CONCURRENCY=32`.

Raise `AGENTFLOW_RUN_WORKERS` until runs stop queuing, and set `AGENTFLOW_MODEL_CONCURRENCY` just under your model quota. Admins can watch `GET /api/capacity`: runs queued, running and waiting, slots in use, and model calls in flight against the limit.

### Slow model replies

Replies from OpenAI-compatible servers are streamed. While a model works, the run shows what it is doing:
- **Getting ready / Loading tools:** the agent is loading its tools. MCP servers are asked together, and each one is given `AGENTFLOW_MCP_LIST_SECONDS` (20). A listing is kept for an hour. It is fetched again when the connection drops, when the server is saved or tested, or when the hour is up. A server that does not answer in time falls back to the list it already has, or the agent starts without it.
- **Sending the context to the model:** the request, with its size, is on its way.
- **Context sent, waiting for the first token:** the server has the request and has not started replying.
- **Waiting for the model, no reply yet:** the server is queuing the request or reading a long prompt.
- **Model thinking:** the model is reasoning, with a token count.
- **Model writing:** the model is producing its answer, with a token count.
- **Model busy, retrying:** the server answered HTTP 429 or 5xx.

When a step finishes, the trace shows how long the model took to start replying and how many tokens it wrote. Together these tell a busy server apart from a model that writes a lot.

Reasoning models such as NVIDIA Nemotron, Qwen3 and DeepSeek-R1 think by default, often for thousands of tokens per turn, and an agent makes a turn for every round of tool calls. On vLLM or NIM, turn reasoning off with `AGENTFLOW_OPENAI_EXTRA_BODY={"chat_template_kwargs": {"enable_thinking": false}}`. The option applies to every call, so use it only with a server that accepts it.

| Variable | Default | What it controls |
| --- | --- | --- |
| `AGENTFLOW_MODEL_STREAM` | on | Stream replies. Off waits for the whole reply in one response. |
| `AGENTFLOW_MCP_LIST_SECONDS` | 20 | How long an agent waits for one MCP server to list its tools. Servers are asked together. |
| `AGENTFLOW_MODEL_TIMEOUT_SECONDS` | 600 | Longest wait for the first token, or for the next one while streaming. A reply that keeps streaming is never cut off. A call that times out is not retried. |
| `AGENTFLOW_MODEL_RETRIES` | 4 | Retries when the server is busy (HTTP 429, 5xx) or the connection drops. A `Retry-After` header is honoured. |
| `AGENTFLOW_OPENAI_EXTRA_BODY` | none | JSON object merged into every OpenAI-compatible request. |

### Faster agent turns

- **Tool calls together:** when a model asks for several tools in one turn, they run at the same time (up to `AGENTFLOW_PARALLEL_TOOLS`), and agents are told to ask for independent calls together. A question to the person still runs on its own.
- **Prompt caching:** each turn only adds to the end of the conversation, so the server can reuse the work it did on the rest. vLLM, NIM and OpenAI cache by themselves (on vLLM, prefix caching must be on). On Bedrock, AgentFlow marks the instructions, the tools and the conversation as cacheable; a model that does not support it is asked again without. The trace shows a **Cached** column when the server reports cached tokens (vLLM reports them with `--enable-prompt-tokens-details`).
- **Reused tool results:** within a run, an identical call to `http_fetch` or a read-only MCP tool is answered from the first call for `AGENTFLOW_TOOL_REUSE_SECONDS`, and marked **Reused** in the trace. `current_time`, shared notes and tools that change things are always called.
- **Smaller context, nothing cut:** tool results go to the model whole, up to `AGENTFLOW_TOOL_RESULT_CHARS`. JSON is sent without spacing, runs of blank lines are removed, and a result that is exactly the same as one already in the agent's conversation points to it instead of being repeated. The trace notes how many characters this saved.

| Variable | Default | What it controls |
| --- | --- | --- |
| `AGENTFLOW_PARALLEL_TOOLS` | 4 | Tool calls from one turn that run at the same time. 1 runs them one after another. |
| `AGENTFLOW_PROMPT_CACHE` | on | Bedrock cache points. |
| `AGENTFLOW_TOOL_REUSE_SECONDS` | 120 | How long an identical read-only tool call is answered from the first. 0 always calls again. |
| `AGENTFLOW_TOOL_RESULT_CHARS` | 20000 | Longest tool result passed to the model and kept in the trace. |

```bash
python3 scripts/benchmark.py --workers 16 64 --runs 200 --latency 2
python3 scripts/benchmark.py --workers 64 --runs 200 --rate-limit 40 --model-concurrency 32
```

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

## Thinking, self-review and questions

**Thinking.** In the designer, an agent can have thinking turned on (effort low, medium or high). The model's reasoning is kept in the trace. With self-review on (the default when thinking is on), the agent checks its draft against its tool results and revises it once if it finds a problem.

**Asking the user.** Agents have an `ask_user` tool: a free-text question, a choice (single or multiple), or a list of assumptions. For assumptions the agent lists what it believes without facts or evidence, and you mark each as correct, not quite (with the right answer) or don't know. The run waits in `waiting` until answered, using the approval timeout; an unanswered question tells the agent to carry on and state its assumptions. Notifications (email, Slack, SMS) are not sent for questions yet; they show in Chat, Runs and Approvals.

Over the API a run returns `pending_questions`; answer with `POST /api/questions/{id}/answer` (`choices`, `text`, or `items`) or the MCP tool `answer_question`.

**Images from tools.** When an MCP tool returns an image (such as a ChartFlow chart), it is kept with the run and shown inline: in the trace under the call, and in Chat and Runs under the answer. The agent is told the image id and can place it in its answer with `![description](media:ID)`. Images are served to the run's owner at `/api/media/{id}`; PNG, JPEG, GIF and WebP up to 8 MB, 24 per run.

**What is happening now.** The trace shows a "Right now" panel for a running run: the model being waited on or the tool call in flight, with a live timer. Running tool calls appear as soon as they start. Finished steps show model and tool time. Slow MCP servers fail after 15 s to connect or 120 s to answer, and are not retried for 60 s.

## Keeping data in

Agents are told never to make up web addresses or put data in one. This is also enforced, because a link such as a chart-image URL with the numbers in its query string sends that data to a third party:

- `web_search` searches Google through SerpApi. SerpApi is limited and billed, so every search waits for a person to accept it, whatever the agent's settings, and cannot be allowed for later. The confirmation shows the exact words that will be sent, and Review lets the person change them. Queries that look like they hold an email address, phone or card number, key, token, password, IP address or a saved secret are refused before anyone is asked. A run may make `AGENTFLOW_SEARCH_MAX_PER_RUN` searches (5) and the app `AGENTFLOW_SEARCH_MAX_PER_HOUR` (100, 0 for no limit); a repeat of the same search within an hour is answered from memory. An admin saves the key on the Access page (or sets `AGENTFLOW_SERPAPI_KEY` as a project secret); the key is kept in the data directory with owner-only permissions and is never returned by the API or shown again. Addresses in search results can then be opened with `http_fetch`.
- `http_fetch` opens only an address the user wrote, one found on a page already read in the run (including search results), or a host on `AGENTFLOW_FETCH_ALLOW` (comma separated; a leading dot allows subdomains).
- A tool call whose arguments hold an address that no person or tool supplied is refused.
- In agent output, addresses that nobody supplied, that carry data in the query, or that point to chart and image renderers are replaced by `[link removed]`, and the trace says so.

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

AgentFlow stands alone; nothing here needs another app. To let a registry such as [WeaveFlow](https://github.com/royles/weaveflow) find it and connect it to DocFlow, ChartFlow and AgentFlow:

- `GET /.well-known/flow-service.json` (public, no secrets) describes what AgentFlow offers over MCP, what it needs and the routes that configure it.
- With `AGENTFLOW_HUB_URL`, `AGENTFLOW_HUB_KEY` (the hub's announce key) and `AGENTFLOW_PUBLIC_URL` set, AgentFlow announces itself to the hub at startup. Leave them blank to add it in the hub by hand.
- The hub can share the list of other services with AgentFlow (`PUT /api/peers`, admin only). Anyone signed in can read it with `GET /api/peers`, and agents with the MCP tool `list_peers`. The list holds names, URLs, MCP URLs and capabilities, never tokens, and is empty until a hub shares it.

### Stopping

Press **Stop** (or `Esc`) in a chat, **Stop** on a run, or **Stop all running** on the Runs page. Stopping takes effect at once, even in the middle of a model call or a tool; a queued run never starts and a run waiting for an answer is closed. The work finished so far stays in the trace and the run ends as `cancelled`. An action a tool had already started is not undone. Over REST use `POST /api/runs/{id}/cancel`, `POST /api/conversations/{id}/cancel` or `POST /api/runs/cancel` (optionally `{"flow_id": …}`); over MCP use `cancel_run`.

## Security

- Sign-in with sessions and CSRF protection for the UI; bearer tokens scoped to the API or MCP; OAuth for MCP clients; optional trusted proxy header for SSO.
- Roles: `admin`, `ux`, `api`, `mcp`. Flows, schedules and MCP servers are private to their owner or public; admins see everything.
- `http_fetch` cannot reach private or loopback addresses unless `AGENTFLOW_ALLOW_PRIVATE_URLS` is on. MCP servers are registered by admins, so any address they give is used, including services in the same Cloudera AI workspace. MCP header values are stored server side and never returned or exported.

## Built with

AgentFlow is built on these open-source projects. Each keeps its own licence.

| Project | Used for | Licence |
| --- | --- | --- |
| [FastAPI](https://github.com/fastapi/fastapi) | REST API and serving the UI | MIT |
| [Uvicorn](https://github.com/encode/uvicorn) | ASGI server | BSD-3-Clause |
| [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) | The `/mcp` endpoint (Streamable HTTP) | MIT |
| [boto3](https://github.com/boto/boto3) | AWS Bedrock models | Apache-2.0 |
| [OpenAI Python SDK](https://github.com/openai/openai-python) | OpenAI client API servers | Apache-2.0 |
| [HTTPX](https://github.com/encode/httpx) | Model, MCP and web page calls | BSD-3-Clause |
| [slack_sdk](https://github.com/slackapi/python-slack-sdk) | Slack approval notifications (Socket Mode) | MIT |
| [python-multipart](https://github.com/Kludex/python-multipart) | Form parsing for sign-in and MCP OAuth | Apache-2.0 |
| [@xyflow/react](https://github.com/xyflow/xyflow) | The flow designer canvas | MIT |
| [React](https://github.com/facebook/react) | User interface | MIT |
| [Vite](https://github.com/vitejs/vite) | UI build | MIT |

The flow engine, routing, judge and approvals are AgentFlow's own code. It is designed to run as a [Cloudera AI](https://docs.cloudera.com/machine-learning/cloud/index.html) application.

## Tests

```bash
python3 -m unittest discover -s tests -t .
```

The tests use a fake OpenAI-compatible server with tool calls, so no model or network is needed.
