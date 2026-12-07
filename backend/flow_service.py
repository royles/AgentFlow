"""How AgentFlow describes itself to other Flow services, and tells a hub where it is.

`/.well-known/flow-service.json` (spec `flow-service/1`) lists what this app offers
over MCP, what it needs and the REST routes that configure it. It is public and holds
no secrets, so a hub such as IntelligentFlow can discover the app without a token.

With `AGENTFLOW_HUB_URL`, `AGENTFLOW_HUB_KEY` and `AGENTFLOW_PUBLIC_URL` set, the app
announces its public URL to the hub once at startup, so it appears there by itself.

A hub can also tell this app about the other Flow services (`PUT /api/peers`), so its
users and agents know what else exists (`GET /api/peers`, MCP `list_peers`). The list
holds names, URLs and capabilities only, never tokens. Without a hub it stays empty and
nothing else changes: this app does not depend on the hub or on its peers.
"""

import json
import logging
import os
import threading
import time
import urllib.request

from backend import security
from backend.errors import BadRequest
from backend.settings import data_dir

log = logging.getLogger("agentflow")

SPEC = "flow-service/1"
_TOKENS = {"create": "POST /api/auth/tokens", "list": "GET /api/auth/tokens", "revoke": "DELETE /api/auth/tokens/{id}", "audiences": ["api", "mcp"]}


def manifest() -> dict:
    """`ui` gives paths on this app's own URL where people can see each thing, so a hub can link straight to it."""
    return {
        "spec": SPEC,
        "name": "AgentFlow",
        "kind": "agentflow",
        "version": "0.1",
        "description": "Designs teams of agents as flows; runs them from chat, REST, MCP or a schedule.",
        "mcp": {"path": "/mcp", "transport": "streamable-http", "auth": ["bearer", "oauth"]},
        "provides": [
            {"capability": "agent.run", "via": "mcp", "tools": ["list_flows", "describe_flow", "run_flow", "get_run"]},
            {"capability": "feedback.rate", "via": "mcp", "tools": ["rate_run"]},
        ],
        "consumes": [
            {"capability": "mcp.tools", "configure": {"list": "GET /api/mcp-servers", "create": "POST /api/mcp-servers", "update": "PATCH /api/mcp-servers/{id}", "delete": "DELETE /api/mcp-servers/{id}", "test": "POST /api/mcp-servers/{id}/test"}},
            {"capability": "llm.models", "roles": ["llm", "judge"], "configure": {"read": "GET /api/models", "write": "PUT /api/models", "test": "POST /api/models/test"}},
            {"capability": "registry.peers", "configure": {"read": "GET /api/peers", "write": "PUT /api/peers"}},
        ],
        "tokens": _TOKENS,
        "resources": [
            {"kind": "flow", "label": "Flows", "list": "GET /api/flows", "key": "flows"},
        ],
        "flows": {"create": "POST /api/flows", "get": "GET /api/flows/{id}", "delete": "DELETE /api/flows/{id}", "tool_ref": "mcp:{server_id}"},
        "ui": {
            "home": "/", "models": "/#/models", "peers": "/#/connect", "mcp": "/#/connect", "access": "/#/access",
            "mcp_servers": "/#/tools", "flow": "/#/flow/{id}",
            "resources": {"flow": "/#/flow/{id}"},
        },
        "auth": security.enabled(),
    }


def announce() -> None:
    """Tell the hub where this app is, in the background. Does nothing unless the hub settings are set."""
    hub, key, url = security.env("HUB_URL").rstrip("/"), security.env("HUB_KEY"), security.env("PUBLIC_URL").rstrip("/")
    if not (hub and key and url):
        return

    def send() -> None:
        body = json.dumps({"url": url, "name": "AgentFlow"}).encode()
        request = urllib.request.Request(f"{hub}/api/announce", data=body, method="POST",
                                         headers={"Content-Type": "application/json", "X-Announce-Key": key})
        try:
            with urllib.request.urlopen(request, timeout=30) as reply:
                log.info("Announced %s to the hub at %s: %s", url, hub, reply.status)
        except Exception as exc:  # the hub may not be up yet; it can still find this app by other means
            log.warning("Could not announce to the hub at %s: %s", hub, exc)

    threading.Thread(target=send, name="hub-announce", daemon=True).start()


PEER_FIELDS = ("name", "kind", "url", "mcp_url", "description", "status")
MAX_PEERS = 200


def _peers_path():
    return data_dir() / "peers.json"


def peers() -> dict:
    """The other Flow services a registry told this app about. Empty until one does."""
    try:
        stored = json.loads(_peers_path().read_text())
    except (FileNotFoundError, ValueError):
        stored = {}
    return {"registry": stored.get("registry"), "peers": stored.get("peers") or [], "updated_at": stored.get("updated_at")}


def set_peers(payload: dict) -> dict:
    """Replace the list. Entries without an http(s) URL are dropped; text is trimmed."""
    items = payload.get("peers") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        raise BadRequest('Send {"peers": [{"name", "kind", "url", "mcp_url", "description", "provides", "status"}, ...]}.')
    if len(items) > MAX_PEERS:
        raise BadRequest(f"At most {MAX_PEERS} peers.")
    clean = []
    for item in items:
        if not isinstance(item, dict) or not str(item.get("url") or "").startswith(("http://", "https://")):
            continue
        entry = {key: str(item.get(key) or "").strip()[:500] for key in PEER_FIELDS}
        entry["provides"] = [str(cap)[:60] for cap in item.get("provides") or [] if isinstance(cap, str)][:20]
        clean.append(entry)
    registry = payload.get("registry")
    if isinstance(registry, dict):
        registry = {"name": str(registry.get("name") or "")[:80], "url": str(registry.get("url") or "")[:500]}
    else:
        registry = None
    record = {"registry": registry, "peers": clean, "updated_at": int(time.time() * 1000)}
    path = _peers_path()
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(record, indent=2))
    os.replace(temp, path)
    return record
