"""Flow versions: every saved change to a flow's agents, connections or goal.

Each version keeps the full spec, who saved it, an optional note, and a plain
summary of what changed since the version before. Moving nodes on the canvas is
not a change of behaviour, so it updates the current version instead of making a
new one. Runs record the version they ran, so results can be compared version by
version, and any old version can be restored as a new one.
"""

import copy

from backend import db, flows, flowspec, security
from backend.errors import BadRequest, NotFound

_AGENT_FIELDS = (
    ("role", "role"),
    ("instructions", "instructions"),
    ("model", "model"),
    ("temperature", "temperature"),
    ("max_steps", "tool rounds"),
)


def functional(spec: dict) -> dict:
    """The spec without canvas positions: what decides how the flow behaves."""
    clean = copy.deepcopy(spec or {})
    for node in clean.get("nodes", []):
        node.pop("position", None)
        data = node.get("data")
        if node.get("type") == "input" and isinstance(data, dict) and data.get("channels") == list(flowspec.CHANNELS):
            data.pop("channels", None)
        # Specs saved before approvals existed have neither field; leaving the defaults out keeps them equal.
        if node.get("type") == "agent" and isinstance(data, dict) and not (data.get("approval") or {}).get("tools"):
            data.pop("approval", None)
    if clean.get("approval_policy") == flowspec.policy(None):
        clean.pop("approval_policy", None)
    return clean


def same_behaviour(a: dict, b: dict) -> bool:
    return db.dumps(functional(a)) == db.dumps(functional(b))


def diff(old_spec: dict | None, old_goal: str, new_spec: dict, new_goal: str) -> list[str]:
    """What changed between two versions, as short sentences."""
    if old_spec is None:
        agents = [node["data"]["name"] for node in new_spec.get("nodes", []) if node["type"] == "agent"]
        return [f"Created with {len(agents)} agent{'s' if len(agents) != 1 else ''}: {', '.join(agents)}."]
    changes = []
    if (old_goal or "") != (new_goal or ""):
        changes.append("Changed the goal.")
    old_nodes = {node["id"]: node for node in old_spec.get("nodes", [])}
    new_nodes = {node["id"]: node for node in new_spec.get("nodes", [])}
    name = lambda node: node["data"].get("name") or node["data"].get("label") or node["id"]
    names = {**{k: name(v) for k, v in old_nodes.items()}, **{k: name(v) for k, v in new_nodes.items()}}
    for node_id, node in new_nodes.items():
        if node_id not in old_nodes:
            changes.append(f"Added agent {name(node)}." if node["type"] == "agent" else f"Added {node['type']} {name(node)}.")
    for node_id, node in old_nodes.items():
        if node_id not in new_nodes:
            changes.append(f"Removed agent {name(node)}." if node["type"] == "agent" else f"Removed {node['type']} {name(node)}.")
    for node_id, new in new_nodes.items():
        old = old_nodes.get(node_id)
        if old is None or old["type"] != "agent" or new["type"] != "agent":
            continue
        a, b = old["data"], new["data"]
        label = b["name"]
        if a["name"] != b["name"]:
            changes.append(f"Renamed {a['name']} to {b['name']}.")
        for key, words in _AGENT_FIELDS:
            if a.get(key) != b.get(key):
                changes.append(f"{label}: changed {words}.")
        added = [ref for ref in b.get("tools", []) if ref not in a.get("tools", [])]
        removed = [ref for ref in a.get("tools", []) if ref not in b.get("tools", [])]
        if added:
            changes.append(f"{label}: added tool{'s' if len(added) > 1 else ''} {', '.join(added)}.")
        if removed:
            changes.append(f"{label}: removed tool{'s' if len(removed) > 1 else ''} {', '.join(removed)}.")
        for other in b.get("collaborators", []):
            if other not in a.get("collaborators", []):
                changes.append(f"{label} now consults {names.get(other, other)}.")
        for other in a.get("collaborators", []):
            if other not in b.get("collaborators", []):
                changes.append(f"{label} no longer consults {names.get(other, other)}.")
        if bool(a.get("router")) != bool(b.get("router")):
            changes.append(f"{label}: {'is now' if b.get('router') else 'is no longer'} a router.")
        asked_a, asked_b = a.get("approval", {}).get("tools", []), b.get("approval", {}).get("tools", [])
        newly = [ref for ref in asked_b if ref not in asked_a]
        no_longer = [ref for ref in asked_a if ref not in asked_b]
        if newly:
            changes.append(f"{label}: now asks first before {', '.join(newly)}.")
        if no_longer:
            changes.append(f"{label}: no longer asks first before {', '.join(no_longer)}.")
        gate_a, gate_b = a.get("gate", {}), b.get("gate", {})
        if bool(gate_a.get("enabled")) != bool(gate_b.get("enabled")):
            changes.append(f"{label}: judge gate {'on' if gate_b.get('enabled') else 'off'}.")
        elif gate_b.get("enabled") and gate_a != gate_b:
            changes.append(f"{label}: gate now needs {round(gate_b['threshold'] * 100)} with {gate_b['max_retries']} retr{'y' if gate_b['max_retries'] == 1 else 'ies'}.")
    for node_id, new in new_nodes.items():
        old = old_nodes.get(node_id)
        if old is None or old["type"] != new["type"] or new["type"] not in ("tool", "approval"):
            continue
        a, b = old["data"], new["data"]
        if a.get("name") != b.get("name"):
            changes.append(f"Renamed {new['type']} {a.get('name')} to {b.get('name')}.")
        if new["type"] == "tool":
            if a.get("tool") != b.get("tool"):
                changes.append(f"{b['name']}: now runs {b['tool']} instead of {a.get('tool')}.")
            if a.get("arguments") != b.get("arguments"):
                changes.append(f"{b['name']}: changed its arguments.")
            if bool(a.get("ask_first")) != bool(b.get("ask_first")):
                changes.append(f"{b['name']}: {'now asks first' if b.get('ask_first') else 'no longer asks first'}.")
        elif a.get("prompt") != b.get("prompt"):
            changes.append(f"{b['name']}: changed what the reviewer is asked.")
    policy_a, policy_b = flowspec.policy(old_spec.get("approval_policy")), flowspec.policy(new_spec.get("approval_policy"))
    if policy_a != policy_b:
        changes.append(f"Approvals: up to {policy_b['max_requests']} requests per run, waiting {policy_b['timeout_minutes']} minutes.")
    for node_id, new in new_nodes.items():
        old = old_nodes.get(node_id)
        if old is not None and new["type"] != "agent" and old["data"].get("label") != new["data"].get("label"):
            changes.append(f"Renamed {old['type']} to {name(new)}.")
    old_channels, new_channels = flowspec.accepted_channels(old_spec), flowspec.accepted_channels(new_spec)
    if old_channels != new_channels:
        changes.append(f"Requests now accepted from {flowspec.join_names([flowspec.CHANNEL_NAMES[c] for c in new_channels])}.")
    edge_key = lambda edge: (edge["source"], edge["target"])
    old_edges = {edge_key(e): e for e in old_spec.get("edges", [])}
    new_edges = {edge_key(e): e for e in new_spec.get("edges", [])}
    for key, edge in new_edges.items():
        arrow = f"{names.get(key[0], key[0])} → {names.get(key[1], key[1])}"
        if key not in old_edges:
            changes.append(f"Connected {arrow}" + (f" ({edge['label']})." if edge.get("label") else "."))
        elif old_edges[key].get("label", "") != edge.get("label", ""):
            changes.append(f"Labelled {arrow} {edge.get('label') or '(no label)'}.")
    for key in old_edges:
        if key not in new_edges:
            changes.append(f"Disconnected {names.get(key[0], key[0])} → {names.get(key[1], key[1])}.")
    return changes or ["No change in behaviour."]


def record(conn, flow_id: str, version: int, fields: dict, note: str = "", changes: list[str] | None = None,
           restored_from: int | None = None) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO flow_versions (flow_id, version, name, description, goal, spec, author, note, changes, restored_from, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (flow_id, version, fields["name"], fields["description"], fields["goal"], db.dumps(fields["spec"]), security.current_user() or "",
         str(note or "").strip()[:500], db.dumps(changes or []), restored_from, db.now_ms()),
    )


def touch(conn, flow_id: str, version: int, fields: dict) -> None:
    """Save canvas positions, name and description onto the current version without making a new one."""
    conn.execute(
        "UPDATE flow_versions SET name = ?, description = ?, spec = ? WHERE flow_id = ? AND version = ?",
        (fields["name"], fields["description"], db.dumps(fields["spec"]), flow_id, version),
    )


def _backfill(flow: dict) -> None:
    """Flows saved before versions were kept get their current state as their only version."""
    with db.connection() as conn:
        if conn.execute("SELECT 1 FROM flow_versions WHERE flow_id = ? AND version = ?", (flow["id"], flow["version"])).fetchone():
            return
        conn.execute(
            "INSERT OR IGNORE INTO flow_versions (flow_id, version, name, description, goal, spec, author, note, changes, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (flow["id"], flow["version"], flow["name"], flow["description"], flow["goal"], db.dumps(flow["spec"]), flow["owner"],
             "", db.dumps(["Earliest version kept."]), flow["updated_at"]),
        )


def _public(row, full: bool) -> dict:
    item = dict(row)
    item["changes"] = db.loads(item["changes"], [])
    spec = db.loads(item.pop("spec"), {})
    item["agents"] = [node["data"]["name"] for node in spec.get("nodes", []) if node["type"] == "agent"]
    if full:
        item["spec"] = spec
    return item


def list_versions(flow_ref: str) -> dict:
    """Every version, newest first, with how its runs went."""
    flow = flows.get_flow(flow_ref)
    _backfill(flow)
    mine, params = ("1 = 1", ()) if security.is_admin() else ("username = ?", (security.current_user(),))
    with db.connection() as conn:
        rows = conn.execute("SELECT * FROM flow_versions WHERE flow_id = ? ORDER BY version DESC", (flow["id"],)).fetchall()
        stats = {
            row["flow_version"]: dict(row)
            for row in conn.execute(
                f"SELECT flow_version, COUNT(*) AS runs, SUM(status = 'failed') AS failed, "
                f"AVG(json_extract(judgement, '$.score')) AS score, SUM(json_extract(judgement, '$.verdict') = 'pass') AS pass, "
                f"SUM(json_extract(judgement, '$.verdict') IS NOT NULL) AS judged, SUM(rating = 'up') AS up, SUM(rating = 'down') AS down "
                f"FROM runs WHERE flow_id = ? AND {mine} GROUP BY flow_version",
                (flow["id"], *params),
            )
        }
    items = []
    for row in rows:
        item = _public(row, full=False)
        found = stats.get(row["version"], {})
        item["stats"] = {
            "runs": found.get("runs", 0), "failed": found.get("failed") or 0, "judged": found.get("judged") or 0, "pass": found.get("pass") or 0,
            "score": round(found["score"], 3) if found.get("score") is not None else None, "up": found.get("up") or 0, "down": found.get("down") or 0,
        }
        item["current"] = row["version"] == flow["version"]
        items.append(item)
    return {"flow_id": flow["id"], "current": flow["version"], "versions": items}


def get_version(flow_ref: str, version: int) -> dict:
    flow = flows.get_flow(flow_ref)
    _backfill(flow)
    with db.connection() as conn:
        row = conn.execute("SELECT * FROM flow_versions WHERE flow_id = ? AND version = ?", (flow["id"], int(version))).fetchone()
    if row is None:
        raise NotFound(f"{flow['name']} has no version {version}.")
    return {**_public(row, full=True), "current": int(version) == flow["version"]}


def compare(flow_ref: str, older: int, newer: int) -> dict:
    a, b = get_version(flow_ref, older), get_version(flow_ref, newer)
    return {"from": a["version"], "to": b["version"], "changes": diff(a["spec"], a["goal"], b["spec"], b["goal"])}


def restore(flow_ref: str, version: int, note: str = "") -> dict:
    """Make an old version the current one, as a new version, so nothing is lost."""
    old = get_version(flow_ref, version)
    current = flows.get_flow(flow_ref)
    if same_behaviour(old["spec"], current["spec"]) and old["goal"] == current["goal"]:
        raise BadRequest(f"Version {version} already behaves the same as the current version.")
    return flows.update_flow(current["id"], {
        "spec": old["spec"], "goal": old["goal"], "note": note or f"Restored version {version}.", "restored_from": old["version"],
    })
