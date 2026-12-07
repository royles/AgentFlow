"""Email: send with SMTP, take replies by polling an IMAP mailbox."""

import email as mime
import imaplib
import logging
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, make_msgid, parseaddr

from backend.notify import config, messages, replies

log = logging.getLogger("agentflow")
MAX_PER_POLL = 20


def _smtp():
    v = config.load()
    port = int(v["smtp_port"] or 587)
    if v["smtp_security"] == "ssl":
        server = smtplib.SMTP_SSL(v["smtp_host"], port, timeout=20, context=ssl.create_default_context())
    else:
        server = smtplib.SMTP(v["smtp_host"], port, timeout=20)
        if v["smtp_security"] == "starttls":
            server.starttls(context=ssl.create_default_context())
    if v["smtp_user"]:
        server.login(v["smtp_user"], v["smtp_password"])
    return server


def send(address: str, subject: str, body: str, reply_to_id: str = "") -> str:
    v = config.load()
    message = EmailMessage()
    sender = v["smtp_from"]
    message["From"] = sender if "<" in sender else formataddr(("AgentFlow", sender))
    message["To"] = address
    message["Subject"] = " ".join(subject.split())
    message["Auto-Submitted"] = "auto-generated"
    message["Message-ID"] = make_msgid(domain=(parseaddr(sender)[1].split("@")[-1] or "agentflow.invalid"))
    if reply_to_id:
        message["In-Reply-To"] = message["References"] = " ".join(reply_to_id.split())
    message.set_content(body)
    with _smtp() as server:
        server.send_message(message)
    return message["Message-ID"]


def send_text(address: str, text: str, options: dict | None = None) -> None:
    send(address, "AgentFlow", text)


def send_request(address: str, items: list[dict], group_id: str) -> str:
    subject, body = messages.email_request(items, group_id, config.available()["email"]["reply"])
    return send(address, subject, body)


def send_followup(address: str, group_id: str, text: str, thread: str = "", subject: str = "") -> None:
    send(address, f"{subject or 'Re: Approval needed'} [{messages.reference(group_id, 'email')}]", text, thread)


def _text_of(message) -> str:
    if message.is_multipart():
        for part in message.walk():
            if part.get_content_type() == "text/plain" and not part.get_filename():
                return (part.get_payload(decode=True) or b"").decode(part.get_content_charset() or "utf-8", "replace")
        return ""
    return (message.get_payload(decode=True) or b"").decode(message.get_content_charset() or "utf-8", "replace")


def handle_message(raw: bytes) -> str:
    """Apply one received email. Returns the confirmation to send back, or ''."""
    message = mime.message_from_bytes(raw)
    group = messages.subject_group(str(message.get("Subject", "")), "email")
    sender = parseaddr(str(message.get("From", "")))[1]
    if not group or not sender or message.get("Auto-Submitted", "no").lower() != "no":
        return ""
    reply = replies.answer("email", sender, _text_of(message), group)
    if reply:
        try:
            send_followup(sender, group, reply, str(message.get("Message-ID", "")), str(message.get("Subject", "")).replace(f" [{messages.reference(group, 'email')}]", ""))
        except Exception:
            log.exception("Could not confirm an emailed answer")
    return reply


def poll() -> int:
    v = config.load()
    if not config.available()["email"]["reply"]:
        return 0
    client = imaplib.IMAP4_SSL(v["imap_host"], int(v["imap_port"] or 993), timeout=20) if v["imap_security"] == "ssl" else imaplib.IMAP4(v["imap_host"], int(v["imap_port"] or 143), timeout=20)
    handled = 0
    try:
        client.login(v["imap_user"], v["imap_password"])
        client.select(v["imap_folder"] or "INBOX")
        status, data = client.search(None, "UNSEEN", "SUBJECT", '"[AF:"')
        for number in (data[0].split() if status == "OK" and data and data[0] else [])[:MAX_PER_POLL]:
            status, fetched = client.fetch(number, "(RFC822)")
            client.store(number, "+FLAGS", "\\Seen")
            if status == "OK" and fetched and isinstance(fetched[0], tuple):
                try:
                    handle_message(fetched[0][1])
                    handled += 1
                except Exception:
                    log.exception("Could not read an emailed answer")
    finally:
        try:
            client.logout()
        except Exception:
            pass
    return handled
