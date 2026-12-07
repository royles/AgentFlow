"""Slack: a direct message with buttons, answered by a button or by writing back.

Sending uses the Web API. Buttons and replies arrive over Socket Mode, which the
app opens outward, so nothing needs to reach this server from the internet.
The Slack app needs the scopes chat:write, im:write and im:history, the
message.im event, interactivity turned on, and an app-level token with
connections:write.
"""

import logging
import threading

import httpx

from backend import approvals, db
from backend.errors import BadRequest
from backend.notify import config, messages, replies

log = logging.getLogger("agentflow")
BUTTONS = (("accept", "Accept", "primary"), ("always_accept", "Always accept", None), ("reject", "Reject", "danger"))


def api(method: str, payload: dict) -> dict:
    token = config.get("slack_bot_token")
    reply = httpx.post(f"{config.get('slack_api_url').rstrip('/')}/{method}", json=payload, headers={"Authorization": f"Bearer {token}"}, timeout=15)
    data = reply.json()
    if not data.get("ok"):
        raise RuntimeError(f"Slack said {data.get('error', reply.status_code)}")
    return data


def _dm(user_id: str) -> str:
    return api("conversations.open", {"users": user_id})["channel"]["id"]


def _escape(text: str) -> str:
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def send_text(address: str, text: str, options: dict | None = None, channel: str = "", thread_ts: str = "") -> dict:
    payload = {"channel": channel or _dm(address), "text": text}
    if thread_ts:
        payload["thread_ts"] = thread_ts
    return api("chat.postMessage", payload)


def blocks_for(items: list[dict], answered: bool = False) -> list[dict]:
    blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": f"*Approval needed* in _{_escape(items[0]['flow_name'])}_" + (f"\n{len(items)} actions are waiting." if len(items) > 1 else "")}}]
    for number, item in enumerate(items, 1):
        args = "\n".join(f"{_escape(key)}: {_escape(messages.clip(value if isinstance(value, str) else db.dumps(value), 200))}" for key, value in list(item["arguments"].items())[:5])
        text = f"*{number}. {_escape(item['summary'])}*\n_{messages.IMPACT.get(item['impact'], item['impact'])}_" + (f"\n```{args}```" if args else "")
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": text}})
        if item["status"] == "pending" and not answered:
            actions = []
            for decision, label, style in BUTTONS:
                if decision == "always_accept" and not item["grant_scopes"]:
                    continue
                button = {"type": "button", "text": {"type": "plain_text", "text": label}, "action_id": f"af:{decision}:{item['id']}", "value": item["id"]}
                if style:
                    button["style"] = style
                actions.append(button)
            if item["can_review"]:
                actions.insert(1, {"type": "button", "text": {"type": "plain_text", "text": "Review…"}, "action_id": f"af:review:{item['id']}", "value": item["id"]})
            blocks.append({"type": "actions", "block_id": f"af{number}", "elements": actions})
        elif item["status"] != "pending":
            who = f" by {item['decided_by']}" if item["decided_by"] and item["decided_via"] not in ("system", "permission", "limit") else ""
            blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": f"{_WORDS.get(item['status'], item['status'])}{who}"}]})
    blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": "Or reply here: accept, review <what to change>, always, or reject. " + (f"Open AgentFlow: {messages.link()}" if messages.link() else "")}]})
    return blocks


_WORDS = {"accepted": "Accepted", "auto": "Allowed by a permission", "rejected": "Rejected", "revised": "Sent back for changes", "expired": "No answer, so not done", "cancelled": "The run was stopped", "declined": "Not asked"}


def send_request(address: str, items: list[dict], group_id: str) -> str:
    fallback = f"Approval needed: {messages.clip(items[0]['summary'], 120)}"
    data = api("chat.postMessage", {"channel": _dm(address), "text": fallback, "blocks": blocks_for(items)})
    return f"{data['channel']}:{data['ts']}"


def update_message(ref: str, items: list[dict]) -> None:
    channel, ts = ref.split(":", 1)
    api("chat.update", {"channel": channel, "ts": ts, "text": "Approval answered", "blocks": blocks_for(items, answered=True)})


def _fresh(group_id: str) -> list[dict]:
    return [approvals._public(row) for row in replies.group_rows(group_id)]


def handle_interaction(payload: dict) -> str:
    """A button press. Returns what was done, for tests and logs."""
    if payload.get("type") != "block_actions" or not payload.get("actions"):
        return ""
    action = payload["actions"][0]
    parts = str(action.get("action_id", "")).split(":", 2)
    if len(parts) != 3 or parts[0] != "af":
        return ""
    _, decision, approval_id = parts
    user = (payload.get("user") or {}).get("id", "")
    channel = (payload.get("channel") or {}).get("id") or (payload.get("container") or {}).get("channel_id", "")
    ts = (payload.get("message") or {}).get("ts") or (payload.get("container") or {}).get("message_ts", "")
    with db.connection() as conn:
        row = conn.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone()
    if row is None or not replies.sender_is(row["username"], "slack", user):
        log.warning("Ignored a Slack button from someone who is not the request's verified owner")
        return "ignored"
    if decision == "review":
        send_text("", "Reply in this thread with: review <what to change>, and the agent will revise and ask again.", channel=channel, thread_ts=ts)
        return "review-prompt"
    scopes = db.loads(row["grant_scopes"], [])
    try:
        approvals.decide(approval_id, decision, "", None, "tool" if "tool" in scopes else "exact", 30, actor=row["username"], via="slack", trusted=True)
        result = decision
    except BadRequest as exc:
        result = f"error: {exc}"
    try:
        api("chat.update", {"channel": channel, "ts": ts, "text": "Approval answered", "blocks": blocks_for(_fresh(row["group_id"]), answered=True)})
    except Exception:
        log.exception("Could not update a Slack message")
    return result


def handle_message(event: dict) -> str:
    if event.get("type") != "message" or event.get("subtype") or event.get("bot_id") or event.get("channel_type") != "im":
        return ""
    reply = replies.handle_text("slack", event.get("user", ""), event.get("text", ""))
    if reply:
        send_text("", reply, channel=event["channel"], thread_ts=event.get("thread_ts") or event.get("ts", ""))
    return reply


def process(kind: str, payload: dict) -> None:
    try:
        if kind == "interactive":
            handle_interaction(payload)
        elif kind == "events_api":
            handle_message(payload.get("event") or {})
    except Exception:
        log.exception("Could not handle a Slack %s", kind)


def listen(stop: threading.Event) -> None:
    """Hold a Socket Mode connection open until stopped. Needs the slack_sdk package."""
    from slack_sdk import WebClient
    from slack_sdk.socket_mode import SocketModeClient
    from slack_sdk.socket_mode.response import SocketModeResponse

    client = SocketModeClient(app_token=config.get("slack_app_token"), web_client=WebClient(token=config.get("slack_bot_token"), base_url=config.get("slack_api_url").rstrip("/") + "/"))

    def on_request(sock, request):
        sock.send_socket_mode_response(SocketModeResponse(envelope_id=request.envelope_id))
        process(request.type, request.payload)

    client.socket_mode_request_listeners.append(on_request)
    client.connect()
    try:
        stop.wait()
    finally:
        client.close()
