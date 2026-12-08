"""FastAPI application: JSON API, React UI, and the MCP endpoint."""

import html
import logging
import re
from contextlib import asynccontextmanager
from pathlib import Path

import anyio

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.openapi.utils import get_openapi
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from starlette.middleware.gzip import GZipMiddleware

from backend import (
    accesslog, approvals, builtin_tools, db, designer, executor, flow_service, flows, mcp_servers, media, model_settings, model_test, models, notify, questions, runs, runslots, schedules, search_settings, security, settings, templates, transfer, versions,
)
from backend.errors import BadRequest, Busy, Forbidden, NotFound
from backend.mcp_server import mcp, transport_security
from backend.security import oauth, routes as auth_routes
from backend.security.middleware import PUBLIC_API, BodyLimitMiddleware, HeadersMiddleware, SecurityMiddleware
from backend.settings import ROOT, notify_listeners, run_retention_days, scheduler_enabled

DIST = ROOT / "frontend" / "dist"
log = logging.getLogger("agentflow")

accesslog.install()

# The MCP route is registered on this app, not mounted under a sub-path.
# A Starlette Mount only matches /mcp/ (with a slash). MCP clients post to /mcp.
mcp_app = mcp.streamable_http_app(
    streamable_http_path="/mcp",
    json_response=True,
    stateless_http=True,
    transport_security=transport_security(),
    host="127.0.0.1",
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Every synchronous endpoint and MCP tool runs on one shared pool of threads (anyio's, 40 by default). Requests that
    # wait on a model or an MCP server hold one for seconds, so the pool is made large enough that pages never queue behind them.
    anyio.to_thread.current_default_thread_limiter().total_tokens = settings.http_threads()
    # A mounted Starlette app does not run its own lifespan. The session
    # manager has to be started here or every MCP request fails.
    _call_quietly(security.bootstrap)
    _call_quietly(flow_service.announce)
    _call_quietly(executor.recover)
    _call_quietly(lambda: runs.purge(run_retention_days()))
    if scheduler_enabled():
        schedules.start()
    if notify_listeners():
        notify.start()
    async with mcp.session_manager.run():
        yield
    schedules.stop()
    notify.stop()


API_DESCRIPTION = """REST API for AgentFlow: design agent flows, run and chat with them, schedule them, and read the judge's verdicts.

**Signed in to AgentFlow in this browser?** Then everything on this page works with your own session, including writes.

**External clients use an API token.** Press **Authorize** and paste the token (without the word Bearer). Make one on the
app's **Access** page (choose the `api` audience), or `POST /api/auth/tokens`. From curl:

    curl -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \\
         -d '{"input": "Summarise this week", "wait": true}' $APP_URL/api/flows/$FLOW/runs"""

app = FastAPI(
    title="AgentFlow",
    description=API_DESCRIPTION,
    lifespan=lifespan,
    redirect_slashes=False,
    docs_url=None,
    swagger_ui_parameters={"persistAuthorization": True},
)

_CSRF_FOR_DOCS = """
    window.__csrf = "";
    fetch("api/auth/session", {credentials: "same-origin"}).then((r) => r.json()).then((s) => { window.__csrf = s.csrf || ""; }).catch(() => {});
    const ui = SwaggerUIBundle({
        requestInterceptor: (req) => {
            if (window.__csrf && !/^(GET|HEAD|OPTIONS)$/i.test(req.method) && !req.headers["X-CSRF-Token"]) {
                req.headers["X-CSRF-Token"] = window.__csrf;
            }
            return req;
        },"""


@app.get("/docs", include_in_schema=False)
def docs() -> HTMLResponse:
    page = get_swagger_ui_html(openapi_url="openapi.json", title="AgentFlow API", swagger_ui_parameters=app.swagger_ui_parameters).body.decode()
    return HTMLResponse(page.replace("    const ui = SwaggerUIBundle({", _CSRF_FOR_DOCS, 1))


def _openapi() -> dict:
    if app.openapi_schema:
        return app.openapi_schema
    schema = get_openapi(title=app.title, version="0.1.0", description=app.description, routes=app.routes)
    schema.setdefault("components", {})["securitySchemes"] = {
        "BearerToken": {"type": "http", "scheme": "bearer", "description": "An API token (audience `api`) from the Access page."}
    }
    for path, item in schema.get("paths", {}).items():
        if not path.startswith("/api/") or path in PUBLIC_API:
            continue
        for method, operation in item.items():
            if method in ("get", "post", "put", "patch", "delete"):
                operation["security"] = [{"BearerToken": []}]
    app.openapi_schema = schema
    return schema


app.openapi = _openapi
for route in mcp_app.routes:
    app.router.routes.insert(0, route)
app.add_middleware(SecurityMiddleware)


class CompressMiddleware:
    """Gzip the UI and API. MCP is left alone: its streams must reach clients as they are written."""

    def __init__(self, app):
        self.app = app
        self.gzip = GZipMiddleware(app, minimum_size=1024)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and not scope["path"].startswith("/mcp"):
            return await self.gzip(scope, receive, send)
        return await self.app(scope, receive, send)


app.add_middleware(CompressMiddleware)
app.add_middleware(HeadersMiddleware)
app.add_middleware(BodyLimitMiddleware)
app.include_router(auth_routes.router)
app.include_router(oauth.router)


def _call_quietly(func) -> None:
    try:
        func()
    except Exception:
        log.exception("Startup task failed")


def _http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, Busy):
        return HTTPException(status_code=429, detail=str(exc), headers={"Retry-After": "30"})
    status = 403 if isinstance(exc, Forbidden) else 404 if isinstance(exc, NotFound) else 400
    return HTTPException(status_code=status, detail=str(exc))


def _call(func):
    try:
        return func()
    except (BadRequest, NotFound, Forbidden) as exc:
        raise _http_error(exc) from exc


async def _threaded(func):
    """Model and MCP calls block, so they run on a worker thread to keep the server responsive."""
    return await run_in_threadpool(lambda: _call(func))


def _source(payload: dict) -> str:
    return payload.get("source") if payload.get("source") in ("ui", "test") else "api"


# --- catalog -----------------------------------------------------------------------------------

@app.get("/api/health")
def health() -> JSONResponse:
    """Up and able to reach its database. Public, and shows nothing about the data."""
    try:
        with db.connection() as conn:
            conn.execute("SELECT 1").fetchone()
        database = "ok"
    except Exception:
        log.exception("Health check could not reach the database")
        database = "error"
    body = {"status": "ok" if database == "ok" else "degraded", "database": database, "mcp_path": "/mcp", "scheduler": scheduler_enabled()}
    return JSONResponse(body, status_code=200 if database == "ok" else 503)


@app.get("/api/capacity")
def capacity() -> dict:
    """Admin: how busy the run workers and models are right now, and the limits that apply."""
    holding = runslots.holders()
    with db.connection() as conn:
        counts = {row[0]: row[1] for row in conn.execute("SELECT status, COUNT(*) FROM runs WHERE status IN ('queued', 'running', 'waiting') GROUP BY status")}
        found = {row["id"]: dict(row) for row in conn.execute(
            f"SELECT id, flow_name, status, username, started_at FROM runs WHERE id IN ({', '.join('?' * len(holding))})", holding)} if holding else {}
    return {
        "runs": {status: counts.get(status, 0) for status in ("queued", "running", "waiting")},
        "slots": runslots.stats(),
        "holding": [found.get(run_id, {"id": run_id, "status": "unknown"}) for run_id in holding],
        "models": models.usage(),
        "limits": {
            "run_workers": settings.run_workers(), "run_threads": runslots.pool_size(), "judge_workers": settings.judge_workers(),
            "model_concurrency": settings.model_concurrency(), "max_queued_runs": settings.max_queued_runs(),
            "max_active_runs_per_user": settings.max_active_runs_per_user(), "run_timeout_minutes": settings.run_timeout_seconds() // 60,
        },
    }


@app.get("/.well-known/flow-service.json", include_in_schema=False)
def flow_service_manifest() -> dict:
    """What this app offers and needs, for hubs such as WeaveFlow. Public; no secrets."""
    return flow_service.manifest()


@app.get("/api/peers")
def get_peers() -> dict:
    """The other Flow services in this workspace, as shared by a registry such as WeaveFlow. Names, URLs and capabilities; no secrets."""
    return flow_service.peers()


@app.put("/api/peers")
def put_peers(payload: dict) -> dict:
    """Replace the list of peers: `{"registry": {"name", "url"}, "peers": [...]}`. Admin only; WeaveFlow keeps it up to date."""
    return _call(lambda: flow_service.set_peers(payload))


@app.get("/api/templates")
def list_templates() -> dict:
    return {"templates": templates.list_templates()}


@app.get("/api/tools")
def list_tools() -> dict:
    """Built-in tools, registered MCP servers, and flows that can be used as tools."""
    return {
        "builtin": [tool.public() for tool in builtin_tools.BUILTINS.values()],
        "mcp_servers": [server for server in mcp_servers.list_servers() if server["enabled"]],
        "flows": [{"ref": f"flow:{item['id']}", "name": item["name"], "description": item["description"]} for item in flows.list_flows()],
    }


@app.get("/api/connect")
def connect() -> dict:
    return {
        "mcp_path": "/mcp",
        "transport": "streamable-http",
        "tools": [
            {"name": "list_flows", "description": "List the flows you can run."},
            {"name": "describe_flow", "description": "Show a flow's goal, agents, tools and connections."},
            {"name": "run_flow", "description": "Run a flow on a request and wait for its output, trace and judge verdicts."},
            {"name": "get_run", "description": "Read a run started earlier."},
            {"name": "rate_run", "description": "Thumbs up or down on a run."},
            {"name": "cancel_run", "description": "Stop a run that is queued, running or waiting for approval."},
            {"name": "decide_approval", "description": "Answer an agent's request for approval: accept, review, always_accept or reject."},
        ],
    }


# --- models ------------------------------------------------------------------------------------

@app.get("/api/models")
def get_models() -> dict:
    return model_settings.public(model_settings.load())


@app.put("/api/models")
def put_models(payload: dict) -> dict:
    return _call(lambda: model_settings.save_update(payload))


@app.get("/api/search/settings")
def get_search_settings() -> dict:
    """Admin: whether a web search key is set. The key is never returned."""
    return search_settings.public()


@app.put("/api/search/settings")
def put_search_settings(payload: dict) -> dict:
    return _call(lambda: search_settings.save_update(payload))


@app.post("/api/models/test")
async def test_model(payload: dict) -> dict:
    return await _threaded(lambda: model_test.run(str(payload.get("role") or ""), payload.get("settings") or {}))


# --- flows -------------------------------------------------------------------------------------

@app.get("/api/flows")
def list_flows() -> dict:
    return {"flows": flows.list_flows()}


@app.post("/api/flows", status_code=201)
def create_flow(payload: dict) -> dict:
    return _call(lambda: flows.create_flow(payload))


@app.post("/api/flows/validate")
def validate_flow(payload: dict) -> dict:
    return flows.validate(payload)


@app.post("/api/flows/draft")
async def draft_flow(payload: dict) -> dict:
    return await _threaded(lambda: designer.draft(str(payload.get("description") or "")))


@app.post("/api/flows/import/preview")
def preview_import(payload: dict) -> dict:
    """Check an exported flow document and show what importing it would do: MCP server matches, sub-flows, problems."""
    return _call(lambda: transfer.preview(payload))


@app.post("/api/flows/import", status_code=201)
def import_flow(payload: dict) -> dict:
    """Import an exported flow: `{"document": <export>, "mcp_map": {source id: target id or ""}, "missing_tools": "error" | "drop"}`."""
    return _call(lambda: transfer.import_flow(payload))


@app.get("/api/flows/{flow_id}/export")
def export_flow(flow_id: str, history: bool = False) -> JSONResponse:
    """The flow as a portable `agentflow.flow` document, with the flows and MCP servers it needs. Never includes secrets."""
    document = _call(lambda: transfer.export(flow_id, history))
    filename = re.sub(r"[^A-Za-z0-9_-]+", "-", document["flow"]["name"]).strip("-").lower() or "flow"
    return JSONResponse(document, headers={"Content-Disposition": f'attachment; filename="{filename}.agentflow.json"'})


@app.get("/api/flows/{flow_id}")
def get_flow(flow_id: str) -> dict:
    return _call(lambda: flows.get_flow(flow_id))


@app.put("/api/flows/{flow_id}")
def put_flow(flow_id: str, payload: dict) -> dict:
    return _call(lambda: flows.update_flow(flow_id, payload))


@app.patch("/api/flows/{flow_id}")
def patch_flow(flow_id: str, payload: dict) -> dict:
    return _call(lambda: flows.update_flow(flow_id, payload))


@app.delete("/api/flows/{flow_id}", status_code=204)
def delete_flow(flow_id: str) -> None:
    _call(lambda: flows.delete_flow(flow_id))


@app.get("/api/flows/{flow_id}/versions")
def list_flow_versions(flow_id: str) -> dict:
    """Every saved version, newest first: who saved it, what changed, and how its runs went."""
    return _call(lambda: versions.list_versions(flow_id))


@app.get("/api/flows/{flow_id}/versions/compare")
def compare_flow_versions(flow_id: str, older: int, newer: int) -> dict:
    return _call(lambda: versions.compare(flow_id, older, newer))


@app.get("/api/flows/{flow_id}/versions/{version}")
def get_flow_version(flow_id: str, version: int) -> dict:
    return _call(lambda: versions.get_version(flow_id, version))


@app.post("/api/flows/{flow_id}/versions/{version}/restore")
def restore_flow_version(flow_id: str, version: int, payload: dict | None = None) -> dict:
    """Make an old version current again. It is saved as a new version, so history is never rewritten."""
    return _call(lambda: versions.restore(flow_id, version, str((payload or {}).get("note") or "")))


# --- runs and chat -----------------------------------------------------------------------------

@app.post("/api/flows/{flow_id}/runs", status_code=201)
async def start_run(flow_id: str, payload: dict) -> dict:
    """Start a run. Returns at once with status queued, or with `"wait": true` when it finishes."""
    try:
        return await runs.start_and_wait(flow_id, payload, _source(payload))
    except (BadRequest, NotFound, Forbidden) as exc:
        raise _http_error(exc) from exc


@app.get("/api/runs")
def list_runs(flow_id: str = "", status: str = "", source: str = "", verdict: str = "", limit: int = 50, offset: int = 0) -> dict:
    return _call(lambda: runs.list_runs(flow_id, status, source, verdict, limit, offset))


@app.get("/api/runs/live")
def live_runs() -> dict:
    return _call(runs.live)


@app.get("/api/runs/batch")
def get_runs(ids: str = "") -> dict:
    return _call(lambda: {"runs": runs.get_runs(ids.split(","))})


@app.get("/api/runs/{run_id}")
def get_run(run_id: str) -> dict:
    return _call(lambda: runs.get_run(run_id))


@app.get("/api/media/{media_id}")
def get_media(media_id: str) -> Response:
    mime, data = _call(lambda: media.get(media_id))
    return Response(content=data, media_type=mime, headers={"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff"})


@app.post("/api/runs/cancel")
def cancel_runs(payload: dict | None = None) -> dict:
    payload = payload or {}
    return _call(lambda: runs.cancel_many(str(payload.get("flow_id") or ""), str(payload.get("conversation_id") or "")))


@app.post("/api/runs/{run_id}/cancel")
def cancel_run(run_id: str) -> dict:
    return _call(lambda: runs.cancel(run_id))


@app.post("/api/runs/{run_id}/feedback")
def rate_run(run_id: str, payload: dict) -> dict:
    return _call(lambda: runs.rate(run_id, str(payload.get("rating") or ""), str(payload.get("comment") or "")))


@app.post("/api/runs/{run_id}/judge")
async def judge_run(run_id: str) -> dict:
    return await _threaded(lambda: runs.rejudge(run_id))


@app.get("/api/flows/{flow_id}/conversations")
def list_conversations(flow_id: str) -> dict:
    return _call(lambda: {"conversations": runs.list_conversations(flow_id)})


@app.get("/api/conversations/{conversation_id}")
def get_conversation(conversation_id: str) -> dict:
    return _call(lambda: runs.get_conversation(conversation_id))


@app.post("/api/conversations/{conversation_id}/cancel")
def cancel_conversation(conversation_id: str) -> dict:
    return _call(lambda: runs.cancel_many(conversation_id=conversation_id))


@app.delete("/api/conversations/{conversation_id}", status_code=204)
def delete_conversation(conversation_id: str) -> None:
    _call(lambda: runs.delete_conversation(conversation_id))


@app.get("/api/quality")
def quality(flow_id: str = "", days: int = 30) -> dict:
    return _call(lambda: runs.quality(flow_id, days))


# --- approvals ---------------------------------------------------------------------------------

@app.get("/api/approvals")
def list_approvals(status: str = "pending", limit: int = 50, offset: int = 0, everyone: bool = False) -> dict:
    """Requests to approve what an agent wants to do. status is pending (needs you) or history."""
    return _call(lambda: approvals.list_approvals(status, limit, offset, everyone))


@app.get("/api/approvals/count")
def count_approvals() -> dict:
    return _call(lambda: {"pending": approvals.pending_count()})


@app.get("/api/approvals/{approval_id}")
def get_approval(approval_id: str) -> dict:
    return _call(lambda: approvals.get_approval(approval_id))


@app.post("/api/approvals/{approval_id}/decision")
def decide_approval(approval_id: str, payload: dict) -> dict:
    """Answer a request: decision is accept, review (with note, or edits), always_accept (with scope) or reject."""
    return _call(lambda: approvals.decide(
        approval_id, str(payload.get("decision") or ""), str(payload.get("note") or ""), payload.get("edits"),
        str(payload.get("scope") or "tool"), payload.get("expires_days") or 30, via="api" if _source(payload) == "api" else "ui"))


@app.get("/api/approval-grants")
def list_grants(everyone: bool = False) -> dict:
    return _call(lambda: {"grants": approvals.list_grants(everyone)})


@app.delete("/api/approval-grants/{grant_id}")
def revoke_grant(grant_id: str) -> dict:
    return _call(lambda: approvals.revoke_grant(grant_id))


# --- questions from agents -----------------------------------------------------------------------

@app.get("/api/questions")
def list_questions(status: str = "pending", limit: int = 50, offset: int = 0, everyone: bool = False) -> dict:
    """Questions agents have put to you. status is pending (needs you) or history."""
    return _call(lambda: questions.list_questions(status, limit, offset, everyone))


@app.get("/api/questions/count")
def count_questions() -> dict:
    return _call(lambda: {"pending": questions.pending_count()})


@app.get("/api/questions/{question_id}")
def get_question(question_id: str) -> dict:
    return _call(lambda: questions.get(question_id))


@app.post("/api/questions/{question_id}/answer")
def answer_question(question_id: str, payload: dict) -> dict:
    """Answer an agent's question: `choices` (a list of the options picked) and/or `text`. For a list of assumptions, `items`: a list of
    {id, response: confirm|correct|unknown, text}, one for each assumption."""
    return _call(lambda: questions.answer(
        question_id, payload.get("choices"), str(payload.get("text") or ""), via="api" if _source(payload) == "api" else "ui", items=payload.get("items")))


# --- notifications -----------------------------------------------------------------------------

@app.get("/api/notify/prefs")
def get_notify_prefs() -> dict:
    """How you are told about requests: browser, email, Slack, SMS or WhatsApp, and which are set up on this server."""
    return _call(lambda: notify.prefs.public(security.current_user()))


@app.put("/api/notify/prefs/{channel}")
def set_notify_channel(channel: str, payload: dict) -> dict:
    return _call(lambda: notify.prefs.set_channel(security.current_user(), channel, payload))


@app.post("/api/notify/prefs/{channel}/verify")
async def verify_notify_channel(channel: str) -> dict:
    return await _threaded(lambda: notify.prefs.start_verification(security.current_user(), channel))


@app.post("/api/notify/prefs/{channel}/confirm")
def confirm_notify_channel(channel: str, payload: dict) -> dict:
    return _call(lambda: notify.prefs.confirm(security.current_user(), channel, str(payload.get("code") or "")))


@app.post("/api/notify/prefs/{channel}/test")
async def test_notify_channel(channel: str) -> dict:
    return await _threaded(lambda: notify.send_test(security.current_user(), channel))


@app.put("/api/notify/settings")
def set_notify_settings(payload: dict) -> dict:
    return _call(lambda: notify.prefs.set_general(security.current_user(), payload))


@app.get("/api/notify/delivery")
def get_delivery() -> dict:
    """Admin: the mail, Slack and Twilio settings. Secrets are never returned."""
    return notify.config.public()


@app.put("/api/notify/delivery")
def set_delivery(payload: dict) -> dict:
    return _call(lambda: notify.config.save_update(payload))


@app.post("/api/notify/twilio")
async def twilio_reply(request: Request) -> Response:
    """Twilio posts replies here when it can reach this server. Only a correctly signed request is accepted."""
    form = {key: str(value) for key, value in (await request.form()).items()}
    base = notify.config.get("public_url").rstrip("/")
    if not base:
        raise HTTPException(status_code=404, detail="Not set up.")
    answer = await run_in_threadpool(lambda: notify.sms.webhook(f"{base}/api/notify/twilio", form, request.headers.get("x-twilio-signature", "")))
    if answer is None:
        raise HTTPException(status_code=403, detail="Bad signature.")
    body = f"<Response><Message>{html.escape(answer)}</Message></Response>" if answer else "<Response/>"
    return Response(content=body, media_type="application/xml")


# --- schedules ---------------------------------------------------------------------------------

@app.get("/api/schedules")
def list_schedules(flow_id: str = "") -> dict:
    return {"schedules": schedules.list_schedules(flow_id)}


@app.get("/api/schedules/preview")
def preview_schedule(cron: str = "", timezone: str = "UTC") -> dict:
    return _call(lambda: schedules.preview(cron, timezone))


@app.post("/api/schedules", status_code=201)
def create_schedule(payload: dict) -> dict:
    return _call(lambda: schedules.create(payload))


@app.patch("/api/schedules/{schedule_id}")
def update_schedule(schedule_id: str, payload: dict) -> dict:
    return _call(lambda: schedules.update(schedule_id, payload))


@app.delete("/api/schedules/{schedule_id}", status_code=204)
def delete_schedule(schedule_id: str) -> None:
    _call(lambda: schedules.delete(schedule_id))


@app.post("/api/schedules/{schedule_id}/run")
def run_schedule(schedule_id: str) -> dict:
    return _call(lambda: schedules.run_now(schedule_id))


# --- MCP servers (tools from elsewhere) --------------------------------------------------------

@app.get("/api/mcp-servers")
def list_mcp_servers() -> dict:
    return {"servers": mcp_servers.list_servers()}


@app.post("/api/mcp-servers", status_code=201)
def create_mcp_server(payload: dict) -> dict:
    return _call(lambda: mcp_servers.create(payload))


@app.patch("/api/mcp-servers/{server_id}")
def update_mcp_server(server_id: str, payload: dict) -> dict:
    return _call(lambda: mcp_servers.update(server_id, payload))


@app.delete("/api/mcp-servers/{server_id}", status_code=204)
def delete_mcp_server(server_id: str) -> None:
    _call(lambda: mcp_servers.delete(server_id))


@app.post("/api/mcp-servers/{server_id}/test")
async def test_mcp_server(server_id: str) -> dict:
    return await _threaded(lambda: mcp_servers.test(server_id))


@app.get("/api/mcp-servers/{server_id}/tools")
async def mcp_server_tools(server_id: str) -> dict:
    return await _threaded(lambda: {"tools": mcp_servers.list_tools(server_id)})


# --- the UI ------------------------------------------------------------------------------------

NO_CACHE = {"Cache-Control": "no-cache"}
IMMUTABLE = {"Cache-Control": "public, max-age=31536000, immutable"}

@app.get("/")
def index():
    page = DIST / "index.html"
    if page.is_file():
        return FileResponse(page, headers=NO_CACHE)
    return {"message": "AgentFlow API is running. Build frontend/ to serve the UI.", "mcp_path": "/mcp"}


@app.get("/{asset_path:path}")
def frontend(asset_path: str):
    if asset_path.startswith("api") or asset_path == "mcp" or asset_path.startswith("mcp/"):
        raise HTTPException(status_code=404, detail="Not found.")
    candidate = _safe_file(asset_path)
    if candidate is not None:
        # Built assets have a content hash in their names, so browsers may keep them for good.
        cache = IMMUTABLE if asset_path.startswith("assets/") else {"Cache-Control": "public, max-age=3600"}
        return FileResponse(candidate, headers=cache)
    if "." in Path(asset_path).name:
        raise HTTPException(status_code=404, detail="Not found.")
    page = DIST / "index.html"
    if page.is_file():
        return FileResponse(page, headers=NO_CACHE)
    raise HTTPException(status_code=404, detail="Not found.")


def _safe_file(asset_path: str) -> Path | None:
    if not asset_path or ".." in asset_path.split("/"):
        return None
    candidate = (DIST / asset_path).resolve()
    if not candidate.is_relative_to(DIST.resolve()):
        return None
    return candidate if candidate.is_file() else None
