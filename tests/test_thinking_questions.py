"""Agents that think and check their own work, and agents that ask the person for input."""

import time
import unittest

from backend import executor, flowspec
from backend.errors import BadRequest
from tests import fake_openai
from tests.helpers import Server, shared_app_server
from tests.test_agentflow import login, make_user


def one_agent(**data):
    agent = {"id": "writer", "type": "agent", "data": {"name": "Writer", "role": "Writes the note", "instructions": "Write it.", **data}}
    return {
        "goal": "Send a good note",
        "nodes": [{"id": "input", "type": "input"}, agent, {"id": "output", "type": "output"}],
        "edges": [{"source": "input", "target": "writer"}, {"source": "writer", "target": "output"}],
    }


class SpecTests(unittest.TestCase):
    def clean(self, **data):
        spec = flowspec.normalise(one_agent(**data))
        return next(node for node in spec["nodes"] if node["id"] == "writer")["data"]

    def test_thinking_is_off_by_default_and_checked(self):
        data = self.clean()
        self.assertEqual(data["thinking"], {"enabled": False, "effort": "medium", "self_review": True})
        self.assertFalse(data["ask_user"])
        data = self.clean(thinking={"enabled": True, "effort": "HIGH", "self_review": False}, ask_user=True)
        self.assertEqual(data["thinking"], {"enabled": True, "effort": "high", "self_review": False})
        self.assertTrue(data["ask_user"])
        self.assertEqual(self.clean(thinking={"enabled": True, "effort": "extreme"})["thinking"]["effort"], "medium")

    def test_the_self_review_reply_is_read_strictly(self):
        self.assertEqual(executor.parse_self_review("ASSESSMENT: Thin.\nVERDICT: REVISE\nOUTPUT:\nBetter\ntext"), ("REVISE", "Thin.", "Better\ntext"))
        self.assertEqual(executor.parse_self_review("ASSESSMENT: Fine.\nVERDICT: KEEP")[0], "KEEP")
        self.assertEqual(executor.parse_self_review("I rambled instead")[0], "KEEP")


class QuestionShapeTests(unittest.TestCase):
    def test_a_pick_needs_two_choices(self):
        from backend import questions

        with self.assertRaises(BadRequest):
            questions.clean_arguments({"question": "Which?", "choices": ["only one"]})
        with self.assertRaises(BadRequest):
            questions.clean_arguments({})
        shaped = questions.clean_arguments({"question": "Which?", "choices": ["A", "B", "A"], "multiple": True})
        self.assertEqual(shaped["choices"], ["A", "B"])
        self.assertTrue(shaped["multiple"])

    def test_assumptions_are_numbered_and_capped(self):
        from backend import questions

        shaped = questions.clean_arguments({"assumptions": [{"assumption": "UK only"}, "Q3", {"assumption": ""}]})
        self.assertEqual([item["id"] for item in shaped["assumptions"]], ["a1", "a2"])
        self.assertEqual(shaped["assumptions"][0]["question"], "Is this right?")
        with self.assertRaises(BadRequest):
            questions.clean_arguments({"assumptions": [{"assumption": f"A{n}"} for n in range(questions.MAX_ASSUMPTIONS + 1)]})


class RunTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = shared_app_server()
        cls.fake = Server(fake_openai.app).start()
        make_user("thinker", ["admin", "ux", "api", "mcp"])
        cls.admin = login(cls.app.url, "thinker")
        models = {"openai": {"base_url": cls.fake.url + "/v1", "api_key": "sk-test"}, "llm": {"provider": "openai", "model": "fake-chat"}, "judge": {"provider": "same"}}
        assert cls.admin.put("/api/models", json=models).status_code == 200

    @classmethod
    def tearDownClass(cls):
        cls.admin.close()
        cls.fake.stop()

    def setUp(self):
        fake_openai.calls.clear()
        fake_openai.self_review_replies.clear()

    def flow(self, **data) -> dict:
        reply = self.admin.post("/api/flows", json={"name": f"Thinker {time.time_ns()}", "spec": one_agent(**data)})
        self.assertEqual(reply.status_code, 201, reply.text)
        return reply.json()

    def start(self, flow, text) -> dict:
        return self.admin.post(f"/api/flows/{flow['id']}/runs", json={"input": text}).json()

    def until(self, run_id, statuses, seconds=20) -> dict:
        deadline = time.time() + seconds
        while time.time() < deadline:
            run = self.admin.get(f"/api/runs/{run_id}").json()
            if run["status"] in statuses:
                return run
            time.sleep(0.1)
        self.fail(f"run stayed {run['status']}")

    def writer(self, run) -> dict:
        return next(step for step in run["steps"] if step["name"] == "Writer")

    def test_thinking_asks_for_reasoning_and_keeps_the_thought_in_the_trace(self):
        run = self.until(self.start(self.flow(thinking={"enabled": True, "effort": "high", "self_review": False}), "Say hello")["id"], ("done",))
        main = [call["body"] for call in fake_openai.calls if call["body"].get("tools") is None and "<self_review>" not in str(call["body"]["messages"])]
        self.assertEqual(main[0].get("reasoning_effort"), "high")
        self.assertNotIn("temperature", main[0])
        thoughts = self.writer(run)["thoughts"]
        self.assertIn("Thinking at high effort", thoughts["thinking"][0]["text"])
        self.assertNotIn("self_review", thoughts)

    def test_without_thinking_nothing_changes(self):
        run = self.until(self.start(self.flow(), "Say hello")["id"], ("done",))
        self.assertNotIn("reasoning_effort", fake_openai.calls[0]["body"])
        self.assertIn("temperature", fake_openai.calls[0]["body"])
        self.assertEqual(set(self.writer(run)["thoughts"]), {"timing"})

    def test_the_agent_checks_its_own_output_and_may_replace_it(self):
        fake_openai.self_review_replies.append("ASSESSMENT: It forgets the date.\nVERDICT: REVISE\nOUTPUT:\nHello, on 7 December.")
        run = self.until(self.start(self.flow(thinking={"enabled": True, "effort": "low"}), "Say hello")["id"], ("done",))
        step = self.writer(run)
        review = step["thoughts"]["self_review"]
        self.assertEqual(review["verdict"], "REVISE")
        self.assertTrue(review["revised"])
        self.assertIn("forgets the date", review["assessment"])
        self.assertEqual(step["output"], "Hello, on 7 December.")
        self.assertIn("my answer to", review["draft"])
        self.assertEqual(run["output"], "Hello, on 7 December.")

    def test_a_kept_draft_is_passed_on_unchanged(self):
        run = self.until(self.start(self.flow(thinking={"enabled": True}), "Say hello")["id"], ("done",))
        step = self.writer(run)
        self.assertEqual(step["thoughts"]["self_review"]["verdict"], "KEEP")
        self.assertFalse(step["thoughts"]["self_review"]["revised"])
        self.assertIn("my answer to 'Say hello'", step["output"])

    def test_a_pick_pauses_the_run_until_the_person_answers(self):
        run = self.start(self.flow(ask_user=True), "Make the deck [ask]")
        waiting = self.until(run["id"], ("waiting",))
        [ask] = waiting["pending_questions"]
        self.assertEqual(ask["question"], "Which format?")
        self.assertEqual(ask["choices"], ["PDF", "Slides"])
        self.assertEqual(self.admin.post(f"/api/questions/{ask['id']}/answer", json={"choices": ["Excel"]}).status_code, 400)
        self.assertEqual(self.admin.get("/api/questions/count").json()["pending"], 1)
        reply = self.admin.post(f"/api/questions/{ask['id']}/answer", json={"choices": ["Slides"]})
        self.assertEqual(reply.status_code, 200, reply.text)
        done = self.until(run["id"], ("done",))
        self.assertIn('They chose: "Slides"', self.writer(done)["output"])
        call = self.writer(done)["tool_calls"][0]
        self.assertEqual(call["name"], "ask_user")
        self.assertEqual(call["question"]["answer"], {"choices": ["Slides"], "text": ""})
        self.assertEqual(self.admin.post(f"/api/questions/{ask['id']}/answer", json={"choices": ["PDF"]}).status_code, 400)

    def test_assumptions_are_confirmed_corrected_or_left_unknown(self):
        run = self.start(self.flow(ask_user=True), "Write the report [assume]")
        [ask] = self.until(run["id"], ("waiting",))["pending_questions"]
        self.assertEqual([item["id"] for item in ask["assumptions"]], ["a1", "a2"])
        self.assertEqual(ask["assumptions"][0]["evidence"], "No region was given.")
        answer = lambda items: self.admin.post(f"/api/questions/{ask['id']}/answer", json={"items": items})
        self.assertEqual(answer([{"id": "a1", "response": "confirm"}]).status_code, 400)
        self.assertEqual(answer([{"id": "a1", "response": "correct"}, {"id": "a2", "response": "unknown"}]).status_code, 400)
        reply = answer([{"id": "a1", "response": "correct", "text": "UK and Ireland"}, {"id": "a2", "response": "unknown"}])
        self.assertEqual(reply.status_code, 200, reply.text)
        output = self.writer(self.until(run["id"], ("done",)))["output"]
        self.assertIn('CORRECTED by the person: "UK and Ireland"', output)
        self.assertIn("NOT KNOWN", output)

    def test_a_question_nobody_answers_expires_and_the_agent_carries_on(self):
        flow = self.flow(ask_user=True)
        spec = flow["spec"] | {"approval_policy": {"max_requests": 3, "timeout_minutes": 1}}
        self.assertEqual(self.admin.put(f"/api/flows/{flow['id']}", json={"spec": spec}).status_code, 200)
        run = self.start(flow, "Make the deck [ask]")
        [ask] = self.until(run["id"], ("waiting",))["pending_questions"]
        from backend import db

        with db.connection() as conn:
            conn.execute("UPDATE questions SET expires_at = ? WHERE id = ?", (db.now_ms() - 1, ask["id"]))
        done = self.until(run["id"], ("done",), 30)
        self.assertIn("Nobody answered", self.writer(done)["output"])
        self.assertEqual(self.admin.get(f"/api/questions/{ask['id']}").json()["status"], "expired")

    def test_stopping_a_waiting_run_closes_its_question(self):
        run = self.start(self.flow(ask_user=True), "Make the deck [ask]")
        [ask] = self.until(run["id"], ("waiting",))["pending_questions"]
        self.assertEqual(self.admin.post(f"/api/runs/{run['id']}/cancel").status_code, 200)
        self.until(run["id"], ("cancelled",))
        self.assertEqual(self.admin.get(f"/api/questions/{ask['id']}").json()["status"], "cancelled")

    def test_an_agent_without_the_setting_has_no_ask_tool(self):
        self.until(self.start(self.flow(), "Make the deck [ask]")["id"], ("done",))
        self.assertTrue(all(not call["body"].get("tools") for call in fake_openai.calls[:1]))

    def test_other_people_cannot_see_or_answer_the_question(self):
        make_user("bystander", ["ux", "api", "mcp"])
        other = login(self.app.url, "bystander")
        try:
            run = self.start(self.flow(ask_user=True), "Make the deck [ask]")
            [ask] = self.until(run["id"], ("waiting",))["pending_questions"]
            self.assertEqual(other.get(f"/api/questions/{ask['id']}").status_code, 404)
            self.assertEqual(other.post(f"/api/questions/{ask['id']}/answer", json={"choices": ["PDF"]}).status_code, 404)
            self.assertEqual(other.get("/api/questions").json()["total"], 0)
            self.admin.post(f"/api/questions/{ask['id']}/answer", json={"choices": ["PDF"]})
            self.until(run["id"], ("done",))
        finally:
            other.close()

    def test_a_flow_version_records_thinking_and_asking(self):
        flow = self.flow()
        spec = one_agent(thinking={"enabled": True, "effort": "high"}, ask_user=True)
        reply = self.admin.put(f"/api/flows/{flow['id']}", json={"spec": spec})
        self.assertEqual(reply.status_code, 200, reply.text)
        versions = self.admin.get(f"/api/flows/{flow['id']}/versions").json()["versions"]
        changes = " ".join(versions[0]["changes"])
        self.assertIn("thinking on", changes)
        self.assertIn("can now ask the user for input", changes)


if __name__ == "__main__":
    unittest.main()
