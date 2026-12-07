"""Flows: create, read, change and delete, with ownership and sharing.

A flow belongs to the user who made it and is private unless shared. Public
flows can be run and chatted with by everyone; only the owner or an admin can
change them. The rule is in the SQL of every query, so a flow the caller may not
see is never returned.
"""

from backend import db, flowspec, security, templates
from backend.errors import BadRequest, Forbidden, NotFound


def _public(row, full: bool = True) -> dict:
    spec = db.loads(row["spec"], {"nodes": [], "edges": []})
    agents = [node for node in spec.get("nodes", []) if node.get("type") == "agent"]
    item = {
        "id": row["id"], "name": row["name"], "description": row["description"], "goal": row["goal"], "owner": row["owner"],
        "visibility": row["visibility"], "version": row["version"], "created_at": row["created_at"], "updated_at": row["updated_at"],
        "agent_count": len(agents), "agents": [node["data"]["name"] for node in agents],
        "can_edit": security.owns(row["owner"]),
    }
    if full:
        item["spec"] = spec
    return item


def list_flows() -> list[dict]:
    where, params = security.visible_sql()
    with db.connection() as conn:
        rows = conn.execute(f"SELECT * FROM flows WHERE {where} ORDER BY lower(name)", params).fetchall()
    return [_public(row, full=False) for row in rows]


def _row(flow_ref: str):
    """A flow by id, or by exact name when that name is unique among the caller's flows."""
    where, params = security.visible_sql()
    with db.connection() as conn:
        row = conn.execute(f"SELECT * FROM flows WHERE id = ? AND {where}", (flow_ref, *params)).fetchone()
        if row is None:
            rows = conn.execute(f"SELECT * FROM flows WHERE lower(name) = lower(?) AND {where}", (flow_ref, *params)).fetchall()
            if len(rows) > 1:
                raise BadRequest(f"More than one flow is called {flow_ref!r}. Use its id.")
            row = rows[0] if rows else None
    if row is None:
        raise NotFound("No such flow.")
    return row


def get_flow(flow_ref: str) -> dict:
    return _public(_row(flow_ref))


def _fields(payload: dict, existing: dict | None) -> dict:
    name = " ".join(str(payload.get("name", existing["name"] if existing else "") or "").split())[:80]
    if not name:
        raise BadRequest("Give the flow a name.")
    description = str(payload.get("description", existing["description"] if existing else "") or "").strip()[:1000]
    spec_in = payload.get("spec", db.loads(existing["spec"], None) if existing else None)
    goal = str(payload.get("goal", (spec_in or {}).get("goal") if isinstance(spec_in, dict) else "") or (existing["goal"] if existing else "")).strip()[:4000]
    if spec_in is None:
        raise BadRequest("Send a spec, or start from a template.")
    spec = flowspec.normalise({**spec_in, "goal": goal})
    _check_tools(spec)
    return {"name": name, "description": description, "goal": spec["goal"], "spec": spec}


def _check_tools(spec: dict) -> None:
    from backend import custom_tools, mcp_servers

    servers = {item["id"] for item in mcp_servers.list_servers()}
    for ref in flowspec.tool_refs(spec):
        if ref.startswith("mcp:") and ref[4:].split("/", 1)[0] not in servers:
            raise BadRequest(f"Tool {ref} refers to an MCP server that is not registered.")
        if ref.startswith("flow:"):
            get_flow(ref[5:])
        if ref.startswith("custom:"):
            custom_tools.get(ref[7:])


def _versions():
    from backend import versions

    return versions


def create_flow(payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise BadRequest("Send the flow as an object.")
    if payload.get("template") and not payload.get("spec"):
        template = templates.get(str(payload["template"]))
        if template is None:
            raise BadRequest("No such template.")
        payload = {"name": template["name"], "description": template["summary"], **payload, "spec": template["spec"]}
    clean = _fields(payload, None)
    if not any(node["position"]["x"] or node["position"]["y"] for node in clean["spec"]["nodes"]):
        clean["spec"] = flowspec.layout(clean["spec"])
    visibility = security.check_visibility(payload.get("visibility"))
    flow_id = db.new_id("flow")
    stamp = db.now_ms()
    with db.connection() as conn:
        conn.execute(
            "INSERT INTO flows (id, name, description, goal, spec, owner, visibility, version, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
            (flow_id, clean["name"], clean["description"], clean["goal"], db.dumps(clean["spec"]), security.new_owner(), visibility, stamp, stamp),
        )
        _versions().record(conn, flow_id, 1, clean, payload.get("note") or "", _versions().diff(None, "", clean["spec"], clean["goal"]))
    return get_flow(flow_id)


def update_flow(flow_ref: str, payload: dict) -> dict:
    row = _row(flow_ref)
    if not security.owns(row["owner"]):
        raise Forbidden("Only the flow's owner or an admin can change it.")
    clean = _fields(payload, dict(row))
    visibility = security.check_visibility(payload.get("visibility"), row["visibility"]) if "visibility" in payload else row["visibility"]
    owner = security.check_new_owner(payload["owner"]) if payload.get("owner") and payload["owner"] != row["owner"] else row["owner"]
    old_spec = db.loads(row["spec"], {})
    changed = not _versions().same_behaviour(old_spec, clean["spec"]) or clean["goal"] != row["goal"]
    if not changed and payload.get("restored_from"):
        raise BadRequest("That version already behaves the same as the current one.")
    version = row["version"] + 1 if changed else row["version"]
    with db.connection() as conn:
        conn.execute(
            "UPDATE flows SET name = ?, description = ?, goal = ?, spec = ?, visibility = ?, owner = ?, version = ?, updated_at = ? WHERE id = ?",
            (clean["name"], clean["description"], clean["goal"], db.dumps(clean["spec"]), visibility, owner, version, db.now_ms(), row["id"]),
        )
        if changed:
            if not conn.execute("SELECT 1 FROM flow_versions WHERE flow_id = ? AND version = ?", (row["id"], row["version"])).fetchone():
                previous = {"name": row["name"], "description": row["description"], "goal": row["goal"], "spec": old_spec}
                _versions().record(conn, row["id"], row["version"], previous, "", ["Earliest version kept."])
            restored = payload.get("restored_from")
            _versions().record(conn, row["id"], version, clean, payload.get("note") or "",
                            _versions().diff(old_spec, row["goal"], clean["spec"], clean["goal"]), int(restored) if restored else None)
        else:
            _versions().touch(conn, row["id"], version, clean)
    return get_flow(row["id"])


def delete_flow(flow_ref: str) -> None:
    row = _row(flow_ref)
    if not security.owns(row["owner"]):
        raise Forbidden("Only the flow's owner or an admin can delete it.")
    with db.connection() as conn:
        conn.execute("DELETE FROM schedules WHERE flow_id = ?", (row["id"],))
        conn.execute("DELETE FROM conversations WHERE flow_id = ?", (row["id"],))
        conn.execute("DELETE FROM flow_versions WHERE flow_id = ?", (row["id"],))
        conn.execute("DELETE FROM flows WHERE id = ?", (row["id"],))


def validate(payload: dict) -> dict:
    """Check a spec without saving it: {"ok": true, "spec": ...} or {"ok": false, "error": ...}."""
    try:
        spec = flowspec.normalise(payload.get("spec") if isinstance(payload, dict) else None)
        _check_tools(spec)
        return {"ok": True, "spec": spec}
    except (BadRequest, NotFound) as exc:
        return {"ok": False, "error": str(exc)}
