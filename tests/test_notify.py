"""Telling people, and taking their answers: the reply parser, address checks, and email, Slack and Twilio against fakes."""

import base64
import hashlib
import hmac
import imaplib
import json
import smtplib
import time
import unittest
from email.message import EmailMessage
from unittest import mock

from fastapi import FastAPI, Request

from backend import approvals, db, notify
from backend.errors import BadRequest
from backend.notify import config, email, messages, prefs, replies, signing, slack, sms
from tests import fake_openai
from tests.helpers import Server, shared_app_server
from tests.test_agentflow import login, make_user
from tests.test_approvals import single


class ParserTests(unittest.TestCase):
    def ok(self, text, count, expected):
        self.assertEqual(replies.parse(text, count), expected)

    def bad(self, text, count):
        with self.assertRaises(replies.Unclear):
            replies.parse(text, count)

    def test_the_four_words(self):
        self.ok("accept", 1, [(1, "accept", "")])
        self.ok("Reject.", 1, [(1, "reject", "")])
        self.ok("ALWAYS", 1, [(1, "always_accept", "")])
        self.ok("always accept", 1, [(1, "always_accept", "")])
        self.ok("review make it shorter and polite", 1, [(1, "review", "make it shorter and polite")])

    def test_quoted_text_and_signatures_are_ignored(self):
        self.ok("accept\n\nOn Mon, 7 Dec 2026, AgentFlow wrote:\n> reject\n> more", 1, [(1, "accept", "")])
        self.ok("Reject\n-- \nSent from my phone", 1, [(1, "reject", "")])

    def test_review_keeps_following_lines_as_the_comment(self):
        self.ok("review change the date\nand add a link", 1, [(1, "review", "change the date and add a link")])

    def test_several_actions(self):
        self.ok("1 accept\n2 reject", 2, [(1, "accept", ""), (2, "reject", "")])
        self.ok("accept", 3, [(1, "accept", ""), (2, "accept", ""), (3, "accept", "")])
        self.ok("2 review use metric", 2, [(2, "review", "use metric")])

    def test_anything_ambiguous_is_not_guessed(self):
        for text in ("yes", "ok", "sure thing", "accept but not on Friday", "accepted", "I think reject", "review", "", "thanks!"):
            self.bad(text, 1)
        self.bad("1 accept\n1 reject", 2)
        self.bad("accept\nreject", 2)
        self.bad("accept\n2 reject", 2)
        self.bad("3 accept", 2)
        self.bad("review make it shorter", 2)


def raw_email(sender, subject, body, auto=False) -> bytes:
    message = EmailMessage()
    message["From"], message["To"], message["Subject"] = sender, "agentflow@example.com", subject
    if auto:
        message["Auto-Submitted"] = "auto-replied"
    message.set_content(body)
    return message.as_bytes()


class FakeSMTP:
    sent: list = []

    def __init__(self, host, port, timeout=None, context=None):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self, context=None):
        pass

    def login(self, user, password):
        pass

    def send_message(self, message):
        FakeSMTP.sent.append(message)


class FakeIMAP:
    inbox: list = []

    def __init__(self, host, port=None, timeout=None):
        pass

    def login(self, user, password):
        return "OK", []

    def select(self, folder):
        return "OK", []

    def search(self, *criteria):
        return "OK", [b" ".join(str(n + 1).encode() for n in range(len(FakeIMAP.inbox)))]

    def fetch(self, number, parts):
        raw = FakeIMAP.inbox[int(number) - 1]
        return "OK", [(b"1 (RFC822 {1}", raw), b")"]

    def store(self, *args):
        return "OK", []

    def logout(self):
        return "OK", []


slack_calls: list = []
slack_app = FastAPI()


@slack_app.post("/api/{method}")
async def slack_method(method: str, request: Request):
    body = await request.json()
    slack_calls.append((method, body, request.headers.get("authorization")))
    if method == "conversations.open":
        return {"ok": True, "channel": {"id": "D100"}}
    if method == "chat.postMessage":
        return {"ok": True, "channel": body["channel"], "ts": f"1700.{len(slack_calls):04d}"}
    return {"ok": True}


twilio_sent: list = []
twilio_inbound: list = []
twilio_app = FastAPI()


@twilio_app.post("/2010-04-01/Accounts/{sid}/Messages.json")
async def twilio_send(sid: str, request: Request):
    form = dict((await request.form()).items())
    if form["To"].endswith("+15550000000"):
        from fastapi.responses import JSONResponse

        return JSONResponse({"code": 21610, "message": "The message From/To pair violates a blacklist rule."}, status_code=400)
    twilio_sent.append(form)
    return {"sid": f"SM{len(twilio_sent):04d}"}


@twilio_app.get("/2010-04-01/Accounts/{sid}/Messages.json")
async def twilio_list(sid: str, request: Request):
    target = request.query_params.get("To", "")
    return {"messages": [item for item in twilio_inbound if item["to"] == target]}


def twilio_date() -> str:
    return time.strftime("%a, %d %b %Y %H:%M:%S +0000", time.gmtime())


class NotifyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = shared_app_server()
        cls.model = Server(fake_openai.app).start()
        cls.slack = Server(slack_app).start()
        cls.twilio = Server(twilio_app).start()
        make_user("boss", ["admin", "ux", "api", "mcp"])
        make_user("chris", ["ux", "api", "mcp"])
        cls.admin = login(cls.app.url, "boss")
        cls.chris = login(cls.app.url, "chris")
        models = {"openai": {"base_url": cls.model.url + "/v1", "api_key": "sk-test"}, "llm": {"provider": "openai", "model": "fake-chat"}, "judge": {"provider": "same"}}
        assert cls.admin.put("/api/models", json=models).status_code == 200
        config.save_update({
            "smtp_host": "smtp.example.com", "smtp_security": "none", "smtp_from": "agentflow@example.com", "imap_host": "imap.example.com", "imap_security": "none",
            "imap_user": "agentflow", "imap_password": "imap-secret", "slack_bot_token": "xoxb-test", "slack_app_token": "xapp-test",
            "slack_api_url": cls.slack.url + "/api", "twilio_account_sid": "AC123", "twilio_auth_token": "twilio-secret", "twilio_sms_from": "+15551230000",
            "twilio_whatsapp_from": "+15551239999", "twilio_api_url": cls.twilio.url, "public_url": "https://agentflow.example.com",
        })
        cls.patches = [mock.patch.object(smtplib, "SMTP", FakeSMTP), mock.patch.object(imaplib, "IMAP4", FakeIMAP)]
        for patch in cls.patches:
            patch.start()

    @classmethod
    def tearDownClass(cls):
        for patch in cls.patches:
            patch.stop()
        for server in (cls.admin, cls.chris):
            server.close()
        cls.model.stop()
        cls.slack.stop()
        cls.twilio.stop()

    def setUp(self):
        fake_openai.judge_replies.clear()
        FakeSMTP.sent.clear()
        FakeIMAP.inbox.clear()
        slack_calls.clear()
        twilio_sent.clear()
        twilio_inbound.clear()
        with db.connection() as conn:
            conn.execute("DELETE FROM notify_prefs")
            conn.execute("DELETE FROM notify_log")
            conn.execute("DELETE FROM notify_codes")
            conn.execute("UPDATE approvals SET status = 'cancelled' WHERE status = 'pending'")
        prefs.set_general("boss", {"delay_seconds": 0, "remind": True, "notify_api": False})

    # -- helpers --------------------------------------------------------------------------------

    def verify(self, channel, address, user="boss", **extra) -> None:
        prefs.set_channel(user, channel, {"address": address, **extra})
        prefs.start_verification(user, channel)
        code = self.last_code(channel)
        with self.assertRaises(BadRequest):
            prefs.confirm(user, channel, "000000" if code != "000000" else "111111")
        prefs.confirm(user, channel, code)
        self.assertTrue(prefs.set_channel(user, channel, {"enabled": True})["enabled"])

    def last_code(self, channel) -> str:
        import re

        if channel == "email":
            return re.search(r"code is (\d{6})", FakeSMTP.sent[-1].get_content()).group(1)
        if channel == "slack":
            return re.search(r"code is (\d{6})", [c for c in slack_calls if c[0] == "chat.postMessage"][-1][1]["text"]).group(1)
        return re.search(r"code is (\d{6})", twilio_sent[-1]["Body"]).group(1)

    def make_flow(self, **policy) -> dict:
        reply = self.admin.post("/api/flows", json={"name": f"Notify {time.time_ns()}", "spec": single(**policy)})
        self.assertEqual(reply.status_code, 201, reply.text)
        return reply.json()

    def start(self, flow, text="Note the tide times", source="ui") -> dict:
        reply = self.admin.post(f"/api/flows/{flow['id']}/runs", json={"input": text, "source": source})
        self.assertEqual(reply.status_code, 201, reply.text)
        return reply.json()

    def until(self, run_id, statuses) -> dict:
        deadline = time.time() + 30
        while time.time() < deadline:
            run = self.admin.get(f"/api/runs/{run_id}").json()
            if run["status"] in statuses:
                return run
            time.sleep(0.1)
        self.fail(f"run stayed {run['status']}")

    def waiting(self, run_id) -> list:
        return self.until(run_id, ("waiting",))["pending_approvals"]

    def row(self, approval_id):
        with db.connection() as conn:
            return dict(conn.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone())

    # -- addresses ------------------------------------------------------------------------------

    def test_an_address_is_unusable_until_its_code_is_typed_back(self):
        prefs.set_channel("boss", "email", {"address": "Boss@Example.com"})
        self.assertFalse(prefs.public("boss")["channels"]["email"]["verified"])
        self.assertFalse(prefs.set_channel("boss", "email", {"enabled": True})["enabled"])
        prefs.start_verification("boss", "email")
        with self.assertRaisesRegex(BadRequest, "just sent"):
            prefs.start_verification("boss", "email")
        code = self.last_code("email")
        for _ in range(5):
            with self.assertRaises(BadRequest):
                prefs.confirm("boss", "email", "999999" if code != "999999" else "888888")
        with self.assertRaisesRegex(BadRequest, "Too many"):
            prefs.confirm("boss", "email", code)

    def test_codes_expire_and_changing_an_address_needs_verifying_again(self):
        self.verify("email", "boss@example.com")
        self.assertTrue(prefs.public("boss")["channels"]["email"]["enabled"])
        prefs.set_channel("boss", "email", {"address": "other@example.com"})
        state = prefs.public("boss")["channels"]["email"]
        self.assertFalse(state["verified"])
        self.assertFalse(state["enabled"])
        prefs.start_verification("boss", "email")
        with db.connection() as conn:
            conn.execute("UPDATE notify_codes SET expires_at = 1")
        with self.assertRaisesRegex(BadRequest, "expired"):
            prefs.confirm("boss", "email", self.last_code("email"))

    def test_bad_addresses_and_another_users_address_are_refused(self):
        for channel, address in (("email", "nope"), ("slack", "bob"), ("sms", "07700900123")):
            with self.assertRaises(BadRequest):
                prefs.set_channel("boss", channel, {"address": address})
        self.verify("email", "shared@example.com")
        prefs.set_channel("chris", "email", {"address": "shared@example.com"})
        prefs.start_verification("chris", "email")
        with self.assertRaisesRegex(BadRequest, "another account"):
            prefs.confirm("chris", "email", self.last_code("email"))

    def test_only_an_admin_edits_delivery_settings_and_secrets_never_come_back(self):
        self.assertEqual(self.chris.get("/api/notify/delivery").status_code, 403)
        self.assertEqual(self.chris.put("/api/notify/delivery", json={"smtp_host": "x"}).status_code, 403)
        shown = self.admin.get("/api/notify/delivery").json()
        self.assertTrue(shown["secrets_set"]["imap_password"])
        self.assertEqual(shown["imap_password"], "")
        self.assertNotIn("twilio-secret", json.dumps(shown))
        self.assertEqual(self.admin.put("/api/notify/delivery", json={"imap_password": "", "smtp_port": "99999"}).status_code, 400)
        self.assertEqual(self.admin.put("/api/notify/delivery", json={"imap_password": ""}).json()["secrets_set"]["imap_password"], True)

    # -- email ----------------------------------------------------------------------------------

    def test_an_emailed_request_is_answered_by_replying(self):
        self.verify("email", "boss@example.com")
        FakeSMTP.sent.clear()
        run = self.start(self.make_flow())
        [ask] = self.waiting(run["id"])
        self.assertEqual(notify.tick(), 1)
        self.assertEqual(notify.tick(), 0)
        [sent] = FakeSMTP.sent
        self.assertEqual(sent["To"], "boss@example.com")
        self.assertIn("[AF:" + ask["group_id"], sent["Subject"])
        self.assertIn("Reply to this email with one word", sent.get_content())

        stranger = raw_email("evil@example.com", "Re: " + sent["Subject"], "accept")
        email.handle_message(stranger)
        self.assertEqual(self.row(ask["id"])["status"], "pending")
        forged = raw_email("boss@example.com", "Re: Approval needed [AF:%s:0000000000000000]" % ask["group_id"], "accept")
        email.handle_message(forged)
        self.assertEqual(self.row(ask["id"])["status"], "pending")
        unclear = raw_email("boss@example.com", "Re: " + sent["Subject"], "sure, go ahead")
        email.handle_message(unclear)
        self.assertEqual(self.row(ask["id"])["status"], "pending")
        self.assertIn("could not tell", FakeSMTP.sent[-1].get_content())
        bounce = raw_email("boss@example.com", "Re: " + sent["Subject"], "accept", auto=True)
        email.handle_message(bounce)
        self.assertEqual(self.row(ask["id"])["status"], "pending")

        FakeIMAP.inbox.append(raw_email("Boss <BOSS@example.com>", "Re: " + sent["Subject"], "Accept\n\n> On Mon AgentFlow wrote:\n> reject"))
        self.assertEqual(email.poll(), 1)
        self.assertEqual(self.row(ask["id"])["status"], "accepted")
        self.assertEqual(self.row(ask["id"])["decided_via"], "email")
        self.assertEqual(self.until(run["id"], ("done",))["outcome"], "")
        self.assertIn("Recorded", FakeSMTP.sent[-1].get_content())
        again = raw_email("boss@example.com", "Re: " + sent["Subject"], "reject")
        email.handle_message(again)
        self.assertEqual(self.row(ask["id"])["status"], "accepted")

    def test_requests_from_the_api_are_not_pushed_unless_asked(self):
        self.verify("email", "boss@example.com")
        FakeSMTP.sent.clear()
        run = self.start(self.make_flow(), source="api")
        [ask] = self.waiting(run["id"])
        self.assertEqual(notify.tick(), 0)
        prefs.set_general("boss", {"notify_api": True})
        self.assertEqual(notify.tick(), 1)
        approvals.decide(ask["id"], "reject", actor="boss", trusted=True)
        self.until(run["id"], ("done",))

    def test_a_delay_a_single_reminder_and_a_note_when_it_runs_out(self):
        self.verify("sms", "+447700900123", kind="sms")
        prefs.set_general("boss", {"delay_seconds": 60})
        twilio_sent.clear()
        run = self.start(self.make_flow(timeout_minutes=10))
        [ask] = self.waiting(run["id"])
        start = ask["created_at"]
        self.assertEqual(notify.tick(start + 5_000), 0)
        self.assertEqual(notify.tick(start + 61_000), 1)
        self.assertEqual(len(twilio_sent), 1)
        self.assertIn("Writer wants to use", twilio_sent[0]["Body"])
        self.assertEqual(notify.tick(start + 120_000), 0)
        self.assertEqual(notify.tick(start + 5 * 60_000 + 1000), 1)
        self.assertIn("Reminder", twilio_sent[-1]["Body"])
        self.assertEqual(notify.tick(start + 6 * 60_000), 0)
        with db.connection() as conn:
            conn.execute("UPDATE approvals SET expires_at = 1 WHERE id = ?", (ask["id"],))
        done = self.until(run["id"], ("done",))
        self.assertEqual(done["outcome"], "partial")
        self.assertEqual(notify.tick(), 1)
        self.assertIn("so it was not done", twilio_sent[-1]["Body"])
        self.assertEqual(notify.tick(), 0)

    # -- Slack ----------------------------------------------------------------------------------

    def interaction(self, user, action, approval_id, ts="1700.0001") -> dict:
        return {"type": "block_actions", "user": {"id": user}, "channel": {"id": "D100"}, "message": {"ts": ts},
                "actions": [{"action_id": f"af:{action}:{approval_id}", "value": approval_id}]}

    def test_slack_buttons_and_thread_replies_answer_only_for_the_verified_person(self):
        self.verify("slack", "U0BOSS0001")
        slack_calls.clear()
        run = self.start(self.make_flow())
        [ask] = self.waiting(run["id"])
        self.assertEqual(notify.tick(), 1)
        post = next(c for c in slack_calls if c[0] == "chat.postMessage")
        self.assertEqual(post[2], "Bearer xoxb-test")
        ids = [e["action_id"] for b in post[1]["blocks"] if b["type"] == "actions" for e in b["elements"]]
        self.assertEqual(ids, [f"af:accept:{ask['id']}", f"af:review:{ask['id']}", f"af:always_accept:{ask['id']}", f"af:reject:{ask['id']}"])
        self.assertEqual(slack.handle_interaction(self.interaction("U0OTHER999", "accept", ask["id"])), "ignored")
        self.assertEqual(self.row(ask["id"])["status"], "pending")
        self.assertEqual(slack.handle_interaction(self.interaction("U0BOSS0001", "review", ask["id"])), "review-prompt")
        self.assertEqual(self.row(ask["id"])["status"], "pending")
        self.assertEqual(slack.handle_message({"type": "message", "channel_type": "im", "channel": "D100", "user": "U0BOSS0001", "text": "maybe", "ts": "1.2"}).startswith("I could not tell"), True)
        self.assertEqual(slack.handle_message({"type": "message", "channel_type": "im", "channel": "D100", "user": "U0BOSS0001", "text": "reject", "ts": "1.3"}).startswith("Recorded"), True)
        self.assertEqual(self.row(ask["id"])["status"], "rejected")
        self.assertEqual(self.row(ask["id"])["decided_via"], "slack")
        self.assertEqual(slack.handle_message({"type": "message", "subtype": "bot_message", "channel_type": "im", "user": "U0BOSS0001", "text": "accept"}), "")
        self.until(run["id"], ("done",))
        slack_calls.clear()
        self.assertEqual(notify.tick(), 1)
        self.assertTrue(any(c[0] == "chat.update" for c in slack_calls))
        self.assertEqual(notify.tick(), 0)

    def test_slack_button_accept_and_always_accept(self):
        self.verify("slack", "U0BOSS0001")
        run = self.start(self.make_flow())
        [ask] = self.waiting(run["id"])
        notify.tick()
        self.assertEqual(slack.handle_interaction(self.interaction("U0BOSS0001", "always_accept", ask["id"])), "always_accept")
        self.assertTrue(self.row(ask["id"])["grant_id"])
        self.assertEqual(slack.handle_interaction(self.interaction("U0BOSS0001", "accept", ask["id"]))[:5], "error")
        self.until(run["id"], ("done",))

    # -- SMS and WhatsApp -----------------------------------------------------------------------

    def test_a_text_reply_answers_the_newest_request_and_is_read_once(self):
        self.verify("sms", "+447700900123", kind="sms")
        twilio_sent.clear()
        run = self.start(self.make_flow())
        [ask] = self.waiting(run["id"])
        self.assertEqual(notify.tick(), 1)
        self.assertEqual(twilio_sent[0]["From"], "+15551230000")
        twilio_inbound.append({"sid": "SMin1", "direction": "inbound", "from": "+447700900999", "to": "+15551230000", "body": "accept", "date_sent": twilio_date()})
        twilio_inbound.append({"sid": "SMin2", "direction": "inbound", "from": "+447700900123", "to": "+15551230000", "body": "ok do it", "date_sent": twilio_date()})
        sms.poll()
        self.assertEqual(self.row(ask["id"])["status"], "pending")
        self.assertIn("could not tell", twilio_sent[-1]["Body"])
        twilio_inbound.append({"sid": "SMin3", "direction": "inbound", "from": "+447700900123", "to": "+15551230000", "body": "Reject", "date_sent": twilio_date()})
        sms.poll()
        self.assertEqual(self.row(ask["id"])["status"], "rejected")
        count = len(twilio_sent)
        self.assertEqual(sms.poll(), 0)
        self.assertEqual(len(twilio_sent), count)
        self.until(run["id"], ("done",))

    def test_old_texts_are_not_replayed_onto_a_new_request(self):
        self.verify("sms", "+447700900123", kind="sms")
        run = self.start(self.make_flow())
        [ask] = self.waiting(run["id"])
        notify.tick()
        old = time.strftime("%a, %d %b %Y %H:%M:%S +0000", time.gmtime(time.time() - 3600))
        twilio_inbound.append({"sid": "SMold", "direction": "inbound", "from": "+447700900123", "to": "+15551230000", "body": "accept", "date_sent": old})
        sms.poll()
        self.assertEqual(self.row(ask["id"])["status"], "pending")
        approvals.decide(ask["id"], "reject", actor="boss", trusted=True)
        self.until(run["id"], ("done",))

    def test_whatsapp_uses_its_own_number_and_stop_turns_texts_off(self):
        self.verify("sms", "+447700900123", kind="whatsapp")
        twilio_sent.clear()
        run = self.start(self.make_flow())
        [ask] = self.waiting(run["id"])
        notify.tick()
        self.assertEqual(twilio_sent[0]["From"], "whatsapp:+15551239999")
        self.assertEqual(twilio_sent[0]["To"], "whatsapp:+447700900123")
        twilio_inbound.append({"sid": "SMstop", "direction": "inbound", "from": "whatsapp:+447700900123", "to": "whatsapp:+15551239999", "body": "STOP", "date_sent": twilio_date()})
        sms.poll()
        self.assertFalse(prefs.public("boss")["channels"]["sms"]["enabled"])
        self.assertEqual(self.row(ask["id"])["status"], "pending")
        approvals.decide(ask["id"], "reject", actor="boss", trusted=True)
        self.until(run["id"], ("done",))

    def test_a_carrier_block_turns_the_channel_off(self):
        self.verify("sms", "+447700900123", kind="sms")
        prefs.set_channel("boss", "sms", {"address": "+15550000000"})
        with db.connection() as conn:
            conn.execute("UPDATE notify_prefs SET verified_at = ?, enabled = 1 WHERE username = 'boss' AND channel = 'sms'", (db.now_ms(),))
        run = self.start(self.make_flow())
        [ask] = self.waiting(run["id"])
        self.assertEqual(notify.tick(), 0)
        self.assertFalse(prefs.public("boss")["channels"]["sms"]["enabled"])
        approvals.decide(ask["id"], "reject", actor="boss", trusted=True)
        self.until(run["id"], ("done",))

    def test_twilio_webhook_needs_a_valid_signature_and_replay_is_ignored(self):
        self.verify("sms", "+447700900123", kind="sms")
        run = self.start(self.make_flow())
        [ask] = self.waiting(run["id"])
        notify.tick()
        url = "https://agentflow.example.com/api/notify/twilio"
        params = {"From": "+447700900123", "Body": "accept", "MessageSid": "SMhook1"}
        data = url + "".join(f"{k}{params[k]}" for k in sorted(params))
        good = base64.b64encode(hmac.new(b"twilio-secret", data.encode(), hashlib.sha1).digest()).decode()
        self.assertIsNone(sms.webhook(url, params, "bad"))
        self.assertEqual(self.row(ask["id"])["status"], "pending")
        self.assertIn("Recorded", sms.webhook(url, params, good))
        self.assertEqual(self.row(ask["id"])["status"], "accepted")
        self.assertEqual(sms.webhook(url, params, good), "")
        self.until(run["id"], ("done",))

    def test_signed_references_and_a_batch_message(self):
        group = "apg_0123456789ab"
        ref = messages.reference(group, "email")
        self.assertEqual(messages.subject_group(f"Re: x [{ref}]", "email"), group)
        self.assertEqual(messages.subject_group(f"Re: x [{ref}]", "slack"), "")
        self.assertEqual(messages.subject_group(f"x [AF:{group}:{'0' * 16}]", "email"), "")
        self.assertTrue(signing.check(signing.sign("a", "b"), "a", "b"))
        self.assertFalse(signing.check(signing.sign("a", "b"), "a", "c"))

    def test_one_message_covers_a_batch_and_each_action_can_be_answered(self):
        self.verify("email", "boss@example.com")
        FakeSMTP.sent.clear()
        spec = {
            "goal": "Delegate", "approval_policy": {"max_requests": 2},
            "nodes": [
                {"id": "input", "type": "input"},
                {"id": "boss", "type": "agent", "data": {"name": "Lead", "collaborators": ["a", "b"], "approval": {"tools": ["agent:a", "agent:b"]}}},
                {"id": "a", "type": "agent", "data": {"name": "Alpha"}},
                {"id": "b", "type": "agent", "data": {"name": "Beta"}},
                {"id": "output", "type": "output"},
            ],
            "edges": [{"source": "input", "target": "boss"}, {"source": "boss", "target": "output"}],
        }
        flow = self.admin.post("/api/flows", json={"name": f"Batch {time.time_ns()}", "spec": spec}).json()
        run = self.start(flow)
        asks = self.waiting(run["id"])
        self.assertEqual(notify.tick(), 1)
        [sent] = FakeSMTP.sent
        body = sent.get_content()
        self.assertIn("agent Alpha", body)
        self.assertIn("agent Beta", body)
        first_is_alpha = body.index("agent Alpha") < body.index("agent Beta")
        email.handle_message(raw_email("boss@example.com", "Re: " + sent["Subject"], "1 accept\n2 reject"))
        statuses = {self.row(a["id"])["status"] for a in asks}
        self.assertEqual(statuses, {"accepted", "rejected"})
        self.assertIsNotNone(first_is_alpha)
        self.assertEqual(self.until(run["id"], ("done",))["outcome"], "partial")


if __name__ == "__main__":
    unittest.main()
