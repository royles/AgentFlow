"""Calls to OpenAI-compatible models: streaming, progress, retries when busy, no retry after a timeout, extra request fields."""

import asyncio
import json
import os
import unittest
from unittest import mock

from backend import openai_compat
from backend.errors import BadRequest
from tests import fake_openai
from tests.helpers import Server

TOOLS = [{"name": "notes_write", "description": "Write a note", "parameters": {"type": "object", "properties": {"key": {"type": "string"}, "value": {"type": "string"}}}}]


class Model:
    """In front of the fake model: refuses the first `busy` calls with 429, waits `delay` seconds, or streams slowly."""

    def __init__(self):
        self.busy, self.delay, self.trickle, self.seen = 0, 0.0, 0.0, []

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await fake_openai.app(scope, receive, send)
        self.seen.append(scope["path"])
        if self.busy:
            self.busy -= 1
            await send({"type": "http.response.start", "status": 429, "headers": [(b"content-type", b"application/json"), (b"retry-after", b"0.1")]})
            await send({"type": "http.response.body", "body": json.dumps({"error": {"message": "Too many requests", "type": "rate_limit"}}).encode()})
            return
        await asyncio.sleep(self.delay)
        if not self.trickle:
            return await fake_openai.app(scope, receive, send)

        async def slow_send(message):
            if message["type"] == "http.response.body" and message.get("body"):
                await asyncio.sleep(self.trickle)
            await send(message)

        await fake_openai.app(scope, receive, slow_send)


class ModelCallTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.model = Model()
        cls.server = Server(cls.model).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()

    def setUp(self):
        self.model.busy, self.model.delay, self.model.trickle, self.model.seen = 0, 0.0, 0.0, []
        openai_compat._clients.clear()
        fake_openai.calls.clear()
        self.creds = {"base_url": self.server.url + "/v1", "api_key": "k"}

    def chat(self, prompt="Plan the day", tools=None, **options):
        return openai_compat.chat(self.creds, "m", "You are Planner, one agent in a flow.", [{"role": "user", "content": prompt}], tools or [], options)

    def test_a_streamed_reply_is_put_back_together_with_its_tool_calls_and_thinking(self):
        reply = self.chat(tools=TOOLS, thinking={"effort": "low"})
        self.assertTrue(fake_openai.calls[-1]["body"]["stream"])
        self.assertEqual(reply["tool_calls"][0]["name"], "notes_write")
        self.assertEqual(reply["tool_calls"][0]["arguments"]["key"], "finding")
        self.assertIn("Thinking at low effort", reply["thinking"][0])
        self.assertEqual(reply["usage"]["output"], 8)
        self.assertIn("first_token_ms", reply["timing"])

    def test_without_streaming_the_reply_is_the_same(self):
        with mock.patch.object(openai_compat, "model_stream", return_value=False):
            reply = self.chat(tools=TOOLS)
        self.assertNotIn("stream", fake_openai.calls[-1]["body"])
        self.assertEqual(reply["tool_calls"][0]["name"], "notes_write")

    def test_busy_replies_are_retried_and_reported(self):
        self.model.busy = 2
        seen = []
        reply = self.chat(progress=seen.append)
        self.assertIn("Planner", reply["text"])
        self.assertEqual([item["retry"] for item in seen if "retry" in item], [1, 2])
        self.assertEqual(next(item["reason"] for item in seen if "retry" in item), "HTTP 429")

    def test_still_busy_after_every_retry_fails_with_a_clear_message(self):
        self.model.busy = 10
        with mock.patch.object(openai_compat, "model_retries", return_value=1), self.assertRaises(BadRequest) as caught:
            self.chat()
        self.assertIn("after 1 retries", str(caught.exception))

    def test_a_call_that_times_out_is_not_asked_again(self):
        self.model.delay = 3
        with mock.patch.object(openai_compat, "model_timeout_seconds", return_value=1), self.assertRaises(BadRequest) as caught:
            self.chat()
        self.assertIn("sent nothing for 1 s", str(caught.exception))
        self.assertEqual(len(self.model.seen), 1)

    def test_the_caller_hears_when_the_context_is_sent_and_when_the_reply_starts(self):
        self.model.delay = 0.2
        seen = []
        self.chat(context_chars=4321, progress=seen.append)
        self.assertEqual(seen[0], {"phase": "sending", "chars": 4321})
        self.assertIn({"phase": "sent", "chars": 4321}, seen)
        self.assertLess(seen.index({"phase": "sent", "chars": 4321}), len(seen))

    def test_a_slow_stream_reports_tokens_so_far(self):
        self.model.trickle = 0.15
        seen = []
        with mock.patch.object(openai_compat, "PROGRESS_EVERY", 0.2):
            self.chat(progress=seen.append)
        self.assertTrue(any(item.get("tokens") for item in seen), seen)

    def test_extra_request_fields_are_sent(self):
        with mock.patch.dict(os.environ, {"AGENTFLOW_OPENAI_EXTRA_BODY": '{"chat_template_kwargs": {"enable_thinking": false}}'}):
            self.chat()
        self.assertEqual(fake_openai.calls[-1]["body"]["chat_template_kwargs"], {"enable_thinking": False})


if __name__ == "__main__":
    unittest.main()


class JudgeScopeTests(unittest.TestCase):
    def test_the_judge_is_told_the_date_and_to_judge_only_against_the_request(self):
        import json
        from datetime import datetime, timezone

        from backend import judge, models

        prompts = []

        def ask(cfg, prompt, role, system=None):
            prompts.append(prompt)
            return json.dumps({"goal_alignment": 5, "intent_fidelity": 5, "role_adherence": 5, "quality": 5, "fulfilment": 5, "verdict": "pass", "reason": "ok"}), {}

        cfg = {"judge": {"provider": "same"}}
        with mock.patch.object(models, "ask", ask), mock.patch.object(models, "model_name", lambda *args: "m"):
            judge.judge_step(cfg, "Plan a day", "Plan Monday", {"name": "A", "role": "r", "instructions": "i"}, "Monday 7 December 2026", [])
            judge.judge_run(cfg, "Plan a day", "Plan Monday", "Monday 7 December 2026", tool_results="- Clock used current_time() and got: 2026-12-08")
        self.assertEqual(len(prompts), 2)
        self.assertIn("<tool_results>", prompts[1])
        self.assertIn("got: 2026-12-08", prompts[1])
        self.assertNotIn("<tool_results>", prompts[0])
        for prompt in prompts:
            self.assertIn(datetime.now(timezone.utc).strftime("%d %B %Y"), prompt)
            self.assertIn("Judge only against the flow goal and the original request", prompt)
            self.assertIn("never mark anything down because it differs from what you remember", prompt)


class JudgeEvidenceTests(unittest.TestCase):
    def test_the_final_judge_sees_what_the_tools_returned(self):
        from backend import db, judge

        run_id = db.new_id("run")
        with db.connection() as conn:
            conn.execute(
                "INSERT INTO runs (id, flow_id, flow_name, spec, input, status, created_at) VALUES (?, 'f', 'F', '{}', 'What is the date?', 'done', ?)", (run_id, db.now_ms())
            )
            conn.execute(
                "INSERT INTO steps (id, run_id, node_id, name, status, tool_calls, started_at) VALUES (?, ?, 'a', 'Clock', 'done', ?, ?)",
                (db.new_id("stp"), run_id, db.dumps([{"name": "current_time", "arguments": {"timezone": "UTC"}, "result": '{"iso": "2026-12-08T19:00:00+00:00"}'}]), db.now_ms()),
            )
        text = judge.evidence(run_id)
        self.assertIn("current_time", text)
        self.assertIn("2026-12-08", text)
