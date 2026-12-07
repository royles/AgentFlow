"""The words of a request, written once for each kind of channel."""

import time

from backend.notify import config, signing

IMPACT = {"read": "reads data", "write": "changes something", "external": "reaches outside", "destructive": "is hard to undo", "flow": "runs another flow", "agent": "asks another agent"}


def clip(text, limit: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def link() -> str:
    base = config.get("public_url").rstrip("/")
    return f"{base}/#/approvals" if base else ""


def minutes_left(items: list[dict]) -> int:
    return max(1, round((min(item["expires_at"] for item in items) - time.time() * 1000) / 60_000))


def reference(group_id: str, channel: str) -> str:
    return f"AF:{group_id}:{signing.sign(group_id, channel)}"


def subject_group(subject: str, channel: str) -> str:
    """The group a reply is about, from the reference in its subject, or '' when missing or forged."""
    import re

    found = re.search(r"\[AF:(apg_[0-9a-f]{12}):([0-9a-f]{16})\]", subject or "")
    return found.group(1) if found and signing.check(found.group(2), found.group(1), channel) else ""


def lines(items: list[dict], detail: bool = True) -> list[str]:
    out = []
    for number, item in enumerate(items, 1):
        out.append(f"{number}. {item['summary']} ({IMPACT.get(item['impact'], item['impact'])})")
        if detail:
            for key, value in list(item["arguments"].items())[:6]:
                out.append(f"     {key}: {clip(value if isinstance(value, str) else __import__('json').dumps(value, ensure_ascii=False), 300)}")
    return out


def email_request(items: list[dict], group_id: str, can_reply: bool) -> tuple[str, str]:
    first = items[0]
    extra = f" and {len(items) - 1} more" if len(items) > 1 else ""
    subject = f"Approval needed: {clip(first['summary'], 90)}{extra} [{reference(group_id, 'email')}]"
    body = [f'An agent in "{first["flow_name"]}" is waiting for your answer.', "", *lines(items), ""]
    if can_reply:
        body += ["Reply to this email with one word:", "  accept   do it this once", "  review   followed by what to change, and the agent will revise and ask again",
                 "  always   accept, and allow this kind of action again for 30 days", "  reject   do not do it", ""]
        if len(items) > 1:
            body += ['To answer each separately, put one per line: "1 accept" and "2 reject".', ""]
    if link():
        body.append(f"Or answer in AgentFlow: {link()}")
    body.append(f"If nobody answers in {minutes_left(items)} minutes, nothing is done (no answer counts as no).")
    return subject, "\n".join(body)


def short_request(items: list[dict], can_reply: bool) -> str:
    if len(items) == 1:
        text = f"AgentFlow: {clip(items[0]['summary'], 160)}."
        reply = " Reply ACCEPT, REVIEW <what to change>, ALWAYS or REJECT." if can_reply else ""
    else:
        text = f"AgentFlow: {len(items)} actions need an answer: " + " ".join(f"{n}) {clip(item['summary'], 70)}." for n, item in enumerate(items[:4], 1))
        reply = ' Reply like "1 accept" and "2 reject".' if can_reply else ""
    if not can_reply and link():
        reply = f" Answer at {link()}"
    return clip(text + reply + f" Expires in {minutes_left(items)} min.", 600)


def expiry_text(items: list[dict]) -> str:
    return f"AgentFlow: no answer to \"{clip(items[0]['summary'], 100)}\"{' and others' if len(items) > 1 else ''}, so it was not done. The agent will report what is left."
