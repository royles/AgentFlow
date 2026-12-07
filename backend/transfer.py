"""Moving flows between AgentFlow instances.

An export is one JSON document:

    {
      "format": "agentflow.flow",
      "format_version": 1,
      "exported_at": "2026-12-04T16:40:00+00:00",
      "source": {"app": "AgentFlow", "flow_id": "flow_…", "version": 7},
      "flow": {"name", "description", "goal", "spec"},
      "history": [{"version", "goal", "spec", "note", "changes", "author", "created_at"}, …],   # optional, oldest first
      "dependencies": {
        "flows": [{"id", "name", "description", "goal", "spec"}, …],     # flows used as tools, at any depth
        "mcp_servers": [{"id", "name", "url", "header_names"}, …],       # never header values
        "custom_tools": [{"id", "name", "tool_name", "description", "kind", "params", "config", "header_names"}, …]
      }
    }

Ids inside the document are the source instance's. On import, MCP servers are
matched to servers registered here (by id, then address, then name) or mapped
by the caller; sub-flows are reused when an identical flow already exists, or
created; custom tools are reused when the same definition exists, or created (their header values never travel, so
set them again); and tool references are rewritten to the new ids. History, when
present, is replayed as versions so the change log travels with the flow.
"""

import datetime as dt

from backend import custom_tools, db, flowspec, flows, mcp_servers, versions
from backend.errors import BadRequest, NotFound

FORMAT = "agentflow.flow"
FORMAT_VERSION = 1
MAX_BYTES = 5_000_000
MAX_DEPENDENCIES = 20
MAX_HISTORY = 200


# --- export ------------------------------------------------------------------------------------

def _refs(spec: dict) -> set[str]:
    refs = set()
    for node in spec.get("nodes", []):
        data = node.get("data") if isinstance(node.get("data"), dict) else {}
        if node.get("type") == "agent":
            refs.update(data.get("tools") or [])
            refs.update((data.get("approval") or {}).get("tools") or [])
        elif node.get("type") == "tool" and data.get("tool"):
            refs.add(data["tool"])
    return refs


def _portable(flow: dict) -> dict:
    return {"id": flow["id"], "name": flow["name"], "description": flow["description"], "goal": flow["goal"], "spec": flow["spec"]}


def export(flow_ref: str, history: bool = False) -> dict:
    flow = flows.get_flow(flow_ref)
    specs = [flow["spec"]]
    past = []
    if history:
        listing = versions.list_versions(flow["id"])["versions"]
        for item in reversed(listing[:MAX_HISTORY]):
            full = versions.get_version(flow["id"], item["version"])
            past.append({key: full[key] for key in ("version", "name", "goal", "spec", "note", "changes", "author", "created_at", "restored_from")})
            specs.append(full["spec"])

    customs: dict[str, dict] = {}
    dependencies, servers, warnings, queue, seen = [], {}, [], [ref for spec in specs for ref in _refs(spec)], {flow["id"]}
    while queue:
        ref = queue.pop(0)
        if ref.startswith("mcp:"):
            server_id = ref[4:].split("/", 1)[0]
            if server_id in servers:
                continue
            try:
                server = mcp_servers.get(server_id)
                servers[server_id] = {key: server[key] for key in ("id", "name", "url", "header_names")}
            except NotFound:
                servers[server_id] = {"id": server_id, "name": server_id, "url": "", "header_names": []}
                warnings.append(f"MCP server {server_id} is no longer registered here.")
        elif ref.startswith("custom:"):
            if ref[7:] in customs:
                continue
            try:
                customs[ref[7:]] = custom_tools.portable(ref[7:])
            except NotFound:
                warnings.append(f"Tool {ref} is missing, so it is not included.")
        elif ref.startswith("flow:") and ref[5:] not in seen:
            seen.add(ref[5:])
            try:
                child = flows.get_flow(ref[5:])
            except NotFound:
                warnings.append(f"Flow {ref[5:]} used as a tool is missing or not visible to you, so it is not included.")
                continue
            dependencies.append(_portable(child))
            queue.extend(_refs(child["spec"]))
    if len(dependencies) > MAX_DEPENDENCIES:
        raise BadRequest(f"This flow uses more than {MAX_DEPENDENCIES} other flows, too many to export together.")
    document = {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "exported_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "source": {"app": "AgentFlow", "flow_id": flow["id"], "version": flow["version"], "owner": flow["owner"]},
        "flow": {key: flow[key] for key in ("name", "description", "goal", "spec")},
        "dependencies": {"flows": dependencies, "mcp_servers": list(servers.values()), "custom_tools": list(customs.values())},
    }
    if history:
        document["history"] = past
    if warnings:
        document["warnings"] = warnings
    return document


# --- import ------------------------------------------------------------------------------------

def _check_document(document) -> dict:
    if not isinstance(document, dict):
        raise BadRequest("Send the exported flow document as a JSON object.")
    if document.get("format") != FORMAT:
        raise BadRequest(f"This is not an AgentFlow export: format must be {FORMAT!r}.")
    try:
        version = int(document.get("format_version") or 0)
    except (TypeError, ValueError):
        version = 0
    if version < 1 or version > FORMAT_VERSION:
        raise BadRequest(f"Format version {document.get('format_version')!r} is not supported here; this instance reads up to {FORMAT_VERSION}.")
    if len(db.dumps(document)) > MAX_BYTES:
        raise BadRequest("The document is too large to import.")
    flow = document.get("flow")
    if not isinstance(flow, dict) or not isinstance(flow.get("spec"), dict):
        raise BadRequest("The document has no flow spec.")
    deps = document.get("dependencies") if isinstance(document.get("dependencies"), dict) else {}
    children = [item for item in deps.get("flows") or [] if isinstance(item, dict) and isinstance(item.get("spec"), dict)]
    servers = [item for item in deps.get("mcp_servers") or [] if isinstance(item, dict) and item.get("id")]
    customs = [item for item in deps.get("custom_tools") or [] if isinstance(item, dict) and item.get("id") and item.get("kind")]
    history = [item for item in document.get("history") or [] if isinstance(item, dict) and isinstance(item.get("spec"), dict)]
    if len(children) > MAX_DEPENDENCIES or len(history) > MAX_HISTORY:
        raise BadRequest("The document has more sub-flows or versions than can be imported.")
    return {"flow": flow, "children": children, "servers": servers, "customs": customs, "history": history}


def _match_servers(servers: list[dict], mapping: dict) -> dict[str, str | None]:
    """Source server id -> target server id, or None when it has no match here."""
    here = mcp_servers.list_servers()
    result = {}
    for server in servers:
        source = str(server["id"])
        if source in mapping:
            target = mapping[source] or None
            if target and target not in {item["id"] for item in here}:
                raise BadRequest(f"MCP server {target!r} chosen for {server.get('name') or source} is not registered here.")
            result[source] = target
            continue
        match = (
            next((item for item in here if item["id"] == source), None)
            or next((item for item in here if server.get("url") and item["url"].rstrip("/") == str(server["url"]).rstrip("/")), None)
            or next((item for item in here if item["name"].lower() == str(server.get("name") or "").lower()), None)
        )
        result[source] = match["id"] if match else None
    return result


def _map_ref(ref: str, servers: dict, flows_map: dict, customs: dict) -> str | None:
    """The reference as it reads on this instance, or None when it has no match here."""
    ref = str(ref)
    if ref.startswith("mcp:"):
        server_id, _, tool = ref[4:].partition("/")
        target = servers.get(server_id)
        return f"mcp:{target}" + (f"/{tool}" if tool else "") if target else None
    if ref.startswith("flow:"):
        target = flows_map.get(ref[5:])
        return f"flow:{target}" if target else None
    if ref.startswith("custom:"):
        target = customs.get(ref[7:])
        return f"custom:{target}" if target else None
    return ref


def _rewrite(spec: dict, servers: dict, flows_map: dict, dropped: list[str], customs: dict | None = None) -> dict:
    customs = customs or {}
    spec = {**spec, "nodes": [dict(node) for node in spec.get("nodes", [])]}
    for node in spec["nodes"]:
        if not isinstance(node.get("data"), dict):
            continue
        name = node["data"].get("name") or node["id"]
        if node.get("type") == "tool":
            target = _map_ref(node["data"].get("tool") or "", servers, flows_map, customs)
            if not target:
                raise BadRequest(f"{name} runs {node['data'].get('tool')}, which is not available here, and a tool step cannot be dropped.")
            node["data"] = {**node["data"], "tool": target}
            continue
        if node.get("type") != "agent":
            continue
        tools = []
        for ref in node["data"].get("tools") or []:
            target = _map_ref(ref, servers, flows_map, customs)
            if target is None:
                dropped.append(f"{name}: {ref}")
            else:
                tools.append(target)
        asked = [target for target in (_map_ref(ref, servers, flows_map, customs) for ref in (node["data"].get("approval") or {}).get("tools") or []) if target]
        node["data"] = {**node["data"], "tools": tools, "approval": {"tools": asked}}
    return spec


def _unique_name(name: str) -> str:
    taken = {item["name"].lower() for item in flows.list_flows()}
    base = " ".join(str(name or "Imported flow").split())[:70] or "Imported flow"
    if base.lower() not in taken:
        return base
    for n in range(2, 100):
        candidate = f"{base} ({n})"
        if candidate.lower() not in taken:
            return candidate
    return f"{base} ({db.new_id('copy')[-4:]})"


def _existing_copy(spec: dict, goal: str) -> dict | None:
    for item in flows.list_flows():
        full = flows.get_flow(item["id"])
        if full["goal"] == (goal or "") and versions.same_behaviour(full["spec"], flowspec.normalise({**spec, "goal": goal})):
            return full
    return None


def preview(payload: dict) -> dict:
    """What an import would do, without changing anything."""
    doc = _check_document(payload.get("document") if isinstance(payload, dict) else None)
    servers = _match_servers(doc["servers"], payload.get("mcp_map") or {})
    here = {item["id"]: item for item in mcp_servers.list_servers()}
    problems = []
    try:
        flowspec.normalise({**doc["flow"]["spec"], "goal": doc["flow"].get("goal", "")})
    except BadRequest as exc:
        problems.append(str(exc))
    agents = [node["data"].get("name") for node in doc["flow"]["spec"].get("nodes", []) if node.get("type") == "agent" and isinstance(node.get("data"), dict)]
    return {
        "name": doc["flow"].get("name") or "Imported flow",
        "import_name": _unique_name(doc["flow"].get("name")),
        "description": doc["flow"].get("description") or "",
        "goal": doc["flow"].get("goal") or "",
        "agents": agents,
        "exported_at": payload["document"].get("exported_at"),
        "source": payload["document"].get("source") or {},
        "history": len(doc["history"]),
        "subflows": [{"id": item.get("id"), "name": item.get("name")} for item in doc["children"]],
        "mcp_servers": [
            {**{key: server.get(key) for key in ("id", "name", "url", "header_names")}, "match": servers[str(server["id"])],
             "match_name": here[servers[str(server["id"])]]["name"] if servers[str(server["id"])] else None}
            for server in doc["servers"]
        ],
        "custom_tools": [{"id": item["id"], "name": item.get("name"), "kind": item.get("kind"), "header_names": item.get("header_names") or []} for item in doc["customs"]],
        "warnings": list(payload["document"].get("warnings") or []),
        "problems": problems,
    }


def import_flow(payload: dict) -> dict:
    """Create the flow (and any sub-flows it needs) from an exported document."""
    if not isinstance(payload, dict):
        raise BadRequest("Send {\"document\": <export>}.")
    doc = _check_document(payload.get("document"))
    missing_tools = str(payload.get("missing_tools") or "error")
    servers = _match_servers(doc["servers"], payload.get("mcp_map") or {})
    chosen = payload.get("mcp_map") or {}
    unmatched = [server for server in doc["servers"] if not servers[str(server["id"])] and str(server["id"]) not in chosen]
    if unmatched and missing_tools != "drop":
        names = ", ".join(f"{item.get('name') or item['id']} ({item.get('url') or 'no address'})" for item in unmatched)
        raise BadRequest(f"These MCP servers are not registered here: {names}. Register them, map them, or import with missing_tools=drop.")

    visibility = payload.get("visibility")
    customs_map: dict[str, str] = {}
    made_tools, secrets_needed = [], []
    for item in doc["customs"]:
        tool_id, made = custom_tools.bring(item)
        customs_map[str(item["id"])] = tool_id
        if made:
            made_tools.append({"id": tool_id, "name": item.get("name")})
            if item.get("header_names"):
                secrets_needed.append(f"{item.get('name')}: set the header values ({', '.join(item['header_names'])}) on the Tools page.")
    note = f"Imported from {doc['flow'].get('name') or 'an export'}" + (f", exported {payload['document'].get('exported_at')}" if payload["document"].get("exported_at") else "") + "."
    children = {str(item.get("id")): item for item in doc["children"]}
    flows_map: dict[str, str] = {}
    created, reused, dropped = [], [], []
    in_progress: set[str] = set()

    def bring(child_id: str) -> str | None:
        if child_id in flows_map:
            return flows_map[child_id]
        child = children.get(child_id)
        if child is None:
            return None
        if child_id in in_progress:
            raise BadRequest("The exported flows use each other in a loop, so they cannot be imported.")
        in_progress.add(child_id)
        for ref in _refs(child["spec"]):
            if ref.startswith("flow:"):
                bring(ref[5:])
        spec = _rewrite(child["spec"], servers, flows_map, dropped, customs_map)
        existing = _existing_copy(spec, child.get("goal") or "")
        if existing:
            flows_map[child_id] = existing["id"]
            reused.append({"id": existing["id"], "name": existing["name"]})
        else:
            made = flows.create_flow({
                "name": _unique_name(child.get("name")), "description": child.get("description") or "", "goal": child.get("goal") or "",
                "spec": spec, "visibility": visibility, "note": note,
            })
            flows_map[child_id] = made["id"]
            created.append({"id": made["id"], "name": made["name"]})
        in_progress.discard(child_id)
        return flows_map[child_id]

    for child_id in children:
        bring(child_id)

    name = " ".join(str(payload.get("name") or "").split()) or _unique_name(doc["flow"].get("name"))
    description = doc["flow"].get("description") or ""
    states = doc["history"] if payload.get("history", True) and doc["history"] else []
    if not states or not versions.same_behaviour(states[-1]["spec"], doc["flow"]["spec"]) or states[-1].get("goal") != doc["flow"].get("goal"):
        states = [*states, {"spec": doc["flow"]["spec"], "goal": doc["flow"].get("goal") or "", "note": ""}]
    flow = None
    for index, state in enumerate(states):
        spec = _rewrite(state["spec"], servers, flows_map, dropped if index == len(states) - 1 else [], customs_map)
        origin = []
        if state.get("version"):
            origin.append(f"v{state['version']}")
        if state.get("author"):
            origin.append(f"by {state['author']}")
        if state.get("created_at"):
            origin.append(dt.datetime.fromtimestamp(int(state["created_at"]) / 1000, dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"))
        text = " ".join(part for part in [f"[{' '.join(origin)}]" if origin else "", str(state.get("note") or "")] if part).strip()
        if index == 0:
            text = f"{note} {text}".strip()
        fields = {"spec": spec, "goal": state.get("goal") or "", "note": text[:500]}
        if flow is None:
            flow = flows.create_flow({"name": name, "description": description, "visibility": visibility, **fields})
        elif not versions.same_behaviour(flow["spec"], flowspec.normalise({**spec, "goal": fields["goal"]})) or flow["goal"] != fields["goal"]:
            flow = flows.update_flow(flow["id"], fields)
    return {"flow": flow, "created_subflows": created, "reused_subflows": reused, "dropped_tools": sorted(set(dropped)), "mcp_mapping": servers,
            "created_tools": made_tools, "notes": secrets_needed}
