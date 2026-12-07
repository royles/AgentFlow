"""Asking first: accept, review, always accept and reject, and the limits that keep a run from being trapped."""

import asyncio
import json
import time
import unittest

import httpx

from backend import approvals, db
from tests import fake_openai
from tests.helpers import Server, shared_app_server
from tests.test_agentflow import login, make_user


def agent(node_id, name, tools=("notes_write",), asks=("notes_write",), **extra):
    data = {"name": name, "role": "Writes notes", "instructions": "Save what you find.", "tools": list(tools), "approval": {"tools": list(asks)}, **extra}
    return {"id": node_id, "type": "agent", "data": data}


def single(**policy):
    return {"goal": "Keep notes", "approval_policy": policy, "nodes": [{"id": "input", "type": "input"}, agent("writer", "Writer"), {"id": "output", "type": "output"}],
            "edges": [{"source": "input", "target": "writer"}, {"source": "writer", "target": "output"}]}


def pipeline(**policy):
    nodes = [{"id": "input", "type": "input"}, agent("one", "First"), agent("two", "Second"), {"id": "output", "type": "output"}]
    return {"goal": "Keep notes", "approval_policy": policy, "nodes": nodes,
            "edges": [{"source": "input", "target": "one"}, {"source": "one", "target": "two"}, {"source": "two", "target": "output"}]}


class ApprovalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = shared_app_server()
        cls.fake = Server(fake_openai.app).start()
        make_user("boss", ["admin", "ux", "api", "mcp"])
        make_user("chris", ["ux", "api", "mcp"])
        cls.admin = login(cls.app.url, "boss")
        cls.chris = login(cls.app.url, "chris")
        models = {"openai": {"base_url": cls.fake.url + "/v1", "api_key": "sk-test"}, "llm": {"provider": "openai", "model": "fake-chat"}, "judge": {"provider": "same"}}
        assert cls.admin.put("/api/models", json=models).status_code == 200

    @classmethod
    def tearDownClass(cls):
        cls.admin.close()
        cls.chris.close()
        cls.fake.stop()

    def setUp(self):
        fake_openai.judge_replies.clear()
        fake_openai.context_replies.clear()

    def flow(self, spec, client=None, name="Notes") -> dict:
        reply = (client or self.admin).post("/api/flows", json={"name": f"{name} {time.time_ns()}", "spec": spec})
        self.assertEqual(reply.status_code, 201, reply.text)
        return reply.json()

    def start(self, flow, text="Note the tide times", client=None, **extra) -> dict:
        reply = (client or self.admin).post(f"/api/flows/{flow['id']}/runs", json={"input": text, **extra})
        self.assertEqual(reply.status_code, 201, reply.text)
        return reply.json()

    def fetch(self, run_id, client=None) -> dict:
        return (client or self.admin).get(f"/api/runs/{run_id}").json()

    def until(self, run_id, statuses, client=None) -> dict:
        deadline = time.time() + 30
        while time.time() < deadline:
            run = self.fetch(run_id, client)
            if run["status"] in statuses:
                return run
            time.sleep(0.1)
        self.fail(f"run stayed {run['status']}, wanted {statuses}")

    def waiting(self, run_id) -> list[dict]:
        return self.until(run_id, ("waiting",))["pending_approvals"]

    def decide(self, approval_id, decision, client=None, **extra):
        return (client or self.admin).post(f"/api/approvals/{approval_id}/decision", json={"decision": decision, **extra})

    def finish(self, run_id) -> dict:
        return self.until(run_id, ("done", "failed", "cancelled"))

    def test_an_ask_first_tool_waits_and_accept_runs_it_once(self):
        run = self.start(self.flow(single()))
        [ask] = self.waiting(run["id"])
        self.assertEqual(ask["tool"]["ref"], "notes_write")
        self.assertEqual(ask["impact"], "write")
        self.assertIn("Writer wants to use", ask["summary"])
        self.assertEqual(ask["status"], "pending")
        self.assertEqual(self.admin.get("/api/approvals/count").json()["pending"], 1 + self.other_pending("boss", ask["id"]))
        self.assertEqual(self.decide(ask["id"], "accept").json()["status"], "accepted")
        done = self.finish(run["id"])
        self.assertEqual(done["status"], "done")
        self.assertEqual(done["outcome"], "")
        call = done["steps"][0]["tool_calls"][0]
        self.assertEqual(call["approval"]["status"], "accepted")
        self.assertFalse(call["error"])
        again = self.decide(ask["id"], "accept")
        self.assertEqual(again.status_code, 400)
        self.assertIn("already answered", again.json()["detail"])

    def other_pending(self, user, skip):
        with db.connection() as conn:
            return conn.execute("SELECT COUNT(*) FROM approvals WHERE status = 'pending' AND username = ? AND id != ?", (user, skip)).fetchone()[0]

    def test_reject_tells_the_agent_and_the_run_is_partial(self):
        run = self.start(self.flow(single()))
        [ask] = self.waiting(run["id"])
        self.decide(ask["id"], "reject", note="Not now")
        done = self.finish(run["id"])
        self.assertEqual(done["status"], "done")
        self.assertEqual(done["outcome"], "partial")
        call = done["steps"][0]["tool_calls"][0]
        self.assertTrue(call["rejected"])
        self.assertFalse(call["error"])
        self.assertIn("Rejected by boss: Not now. This action was NOT performed", call["result"])
        self.assertIn("Rejected by boss", done["output"])

    def test_review_sends_comments_back_and_the_agent_asks_again_at_most_twice(self):
        run = self.start(self.flow(single()))
        [first] = self.waiting(run["id"])
        self.assertTrue(first["can_review"])
        self.assertEqual(self.decide(first["id"], "review").status_code, 400)
        self.assertEqual(self.decide(first["id"], "review", note="Use the metric units").json()["status"], "revised")
        second = self.until_new(run["id"], first["id"])
        self.assertEqual(second["revision"], 1)
        self.assertIn("revised 1", json.dumps(second["arguments"]))
        self.decide(second["id"], "review", note="Shorter")
        third = self.until_new(run["id"], second["id"])
        self.assertFalse(third["can_review"])
        self.assertEqual(self.decide(third["id"], "review", note="Again").status_code, 400)
        self.decide(third["id"], "accept")
        self.assertEqual(self.finish(run["id"])["status"], "done")

    def until_new(self, run_id, old_id) -> dict:
        deadline = time.time() + 30
        while time.time() < deadline:
            for item in self.fetch(run_id)["pending_approvals"]:
                if item["id"] != old_id:
                    return item
            time.sleep(0.1)
        self.fail("the agent did not ask again")

    def test_review_with_edits_accepts_the_edited_action(self):
        run = self.start(self.flow(single()))
        [ask] = self.waiting(run["id"])
        self.assertEqual(self.decide(ask["id"], "review", edits={"nope": 1}).status_code, 400)
        self.assertEqual(self.decide(ask["id"], "review", edits={"value": "edited by a person"}).json()["status"], "accepted")
        call = self.finish(run["id"])["steps"][0]["tool_calls"][0]
        self.assertEqual(call["arguments"]["value"], "edited by a person")

    def test_an_unanswered_request_expires_and_is_never_accepted(self):
        run = self.start(self.flow(single(timeout_minutes=5)))
        [ask] = self.waiting(run["id"])
        with db.connection() as conn:
            conn.execute("UPDATE approvals SET expires_at = 1 WHERE id = ?", (ask["id"],))
        done = self.finish(run["id"])
        self.assertEqual(done["outcome"], "partial")
        self.assertTrue(done["steps"][0]["tool_calls"][0]["rejected"])
        self.assertEqual(self.admin.get(f"/api/approvals/{ask['id']}").json()["status"], "expired")

    def test_the_request_budget_stops_the_asking(self):
        run = self.start(self.flow(pipeline(max_requests=1)))
        [ask] = self.waiting(run["id"])
        self.decide(ask["id"], "accept")
        done = self.finish(run["id"])
        self.assertEqual(done["outcome"], "partial")
        second = done["steps"][1]["tool_calls"][0]
        self.assertTrue(second["rejected"])
        self.assertEqual(second["approval"]["status"], "declined")
        self.assertIn("no more will be asked", second["result"])

    def test_always_accept_skips_asking_next_time_only_when_the_context_fits(self):
        flow = self.flow(single())
        first = self.start(flow, "Note the tide times")
        [ask] = self.waiting(first["id"])
        self.assertIn("tool", ask["grant_scopes"])
        self.assertEqual(self.decide(ask["id"], "always_accept", scope="anywhere").status_code, 400)
        granted = self.decide(ask["id"], "always_accept", scope="tool", expires_days=7).json()
        self.assertTrue(granted["grant_id"])
        self.finish(first["id"])
        self.assertEqual(len([g for g in self.admin.get("/api/approval-grants").json()["grants"] if g["id"] == granted["grant_id"] and g["active"]]), 1)

        second = self.finish(self.start(flow, "Note the weather")["id"])
        self.assertEqual(second["status"], "done")
        self.assertEqual(second["steps"][0]["tool_calls"][0]["approval"]["status"], "auto")

        fake_openai.context_replies.append(json.dumps({"suitable": False, "confidence": 0.9, "reason": "A different purpose."}))
        third = self.start(flow, "Note the wind")
        [again] = self.waiting(third["id"])
        self.decide(again["id"], "reject")
        self.finish(third["id"])

        fake_openai.context_replies.append(json.dumps({"suitable": True, "confidence": 0.5, "reason": "Maybe."}))
        fourth = self.start(flow, "Note the swell")
        [unsure] = self.waiting(fourth["id"])
        self.decide(unsure["id"], "reject")
        self.finish(fourth["id"])

        revoked = self.admin.delete(f"/api/approval-grants/{granted['grant_id']}")
        self.assertEqual(revoked.status_code, 200)
        fifth = self.start(flow, "Note the tide again")
        [asked] = self.waiting(fifth["id"])
        self.decide(asked["id"], "reject")
        self.finish(fifth["id"])

    def test_exact_grants_match_only_the_same_action_without_asking_a_model(self):
        flow = self.flow(single())
        first = self.start(flow, "Note the tide times")
        [ask] = self.waiting(first["id"])
        self.decide(ask["id"], "always_accept", scope="exact")
        self.finish(first["id"])
        before = len(fake_openai.calls)
        same = self.finish(self.start(flow, "Note the tide times")["id"])
        self.assertEqual(same["steps"][0]["tool_calls"][0]["approval"]["status"], "auto")
        self.assertFalse([c for c in fake_openai.calls[before:] if "<grant_context_check>" in json.dumps(c["body"])])
        other = self.start(flow, "Note something else entirely")
        [ask] = self.waiting(other["id"])
        self.decide(ask["id"], "reject")
        self.finish(other["id"])

    def test_one_turn_of_gated_calls_is_one_request(self):
        spec = {
            "goal": "Delegate", "approval_policy": {"max_requests": 1},
            "nodes": [
                {"id": "input", "type": "input"},
                {"id": "boss", "type": "agent", "data": {"name": "Lead", "collaborators": ["a", "b"], "approval": {"tools": ["agent:a", "agent:b"]}}},
                {"id": "a", "type": "agent", "data": {"name": "Alpha", "tools": ["notes_write"]}},
                {"id": "b", "type": "agent", "data": {"name": "Beta", "tools": ["notes_write"]}},
                {"id": "output", "type": "output"},
            ],
            "edges": [{"source": "input", "target": "boss"}, {"source": "boss", "target": "output"}],
        }
        run = self.start(self.flow(spec))
        asks = self.waiting(run["id"])
        self.assertEqual(len(asks), 2)
        self.assertEqual(len({a["group_id"] for a in asks}), 1)
        self.assertTrue(all(a["impact"] == "agent" for a in asks))
        self.decide(asks[0]["id"], "accept")
        self.decide(asks[1]["id"], "reject")
        done = self.finish(run["id"])
        self.assertEqual(done["outcome"], "partial")
        self.assertEqual({s["name"] for s in done["steps"] if s["kind"] == "collaborator"}, {"Alpha"})

    def test_stop_works_while_waiting(self):
        run = self.start(self.flow(single()))
        [ask] = self.waiting(run["id"])
        self.assertEqual(self.admin.post(f"/api/runs/{run['id']}/cancel").status_code, 200)
        self.assertEqual(self.finish(run["id"])["status"], "cancelled")
        self.assertEqual(self.admin.get(f"/api/approvals/{ask['id']}").json()["status"], "cancelled")

    def test_only_the_owner_or_an_admin_can_decide(self):
        run = self.start(self.flow(single(), self.chris), client=self.chris)
        [ask] = self.until(run["id"], ("waiting",), self.chris)["pending_approvals"]
        self.assertEqual(self.decide(ask["id"], "accept").status_code, 200)
        self.finish(run["id"])
        run = self.start(self.flow(single(), self.chris), client=self.chris)
        [ask] = self.until(run["id"], ("waiting",), self.chris)["pending_approvals"]
        make_user("dana", ["ux", "api"])
        dana = login(self.app.url, "dana")
        self.assertEqual(dana.get(f"/api/approvals/{ask['id']}").status_code, 404)
        self.assertEqual(self.decide(ask["id"], "accept", dana).status_code, 404)
        self.assertEqual(dana.get("/api/approvals").json()["total"], 0)
        self.assertEqual(self.chris.get("/api/approvals").json()["total"], 1)
        self.decide(ask["id"], "reject", self.chris)
        self.until(run["id"], ("done",), self.chris)
        history = self.chris.get("/api/approvals?status=history").json()["approvals"]
        self.assertTrue(any(item["id"] == ask["id"] and item["status"] == "rejected" for item in history))

    def test_wait_returns_at_once_with_the_pending_requests(self):
        flow = self.flow(single())
        started = time.time()
        reply = self.admin.post(f"/api/flows/{flow['id']}/runs", json={"input": "Note it", "wait": True, "timeout": 120})
        self.assertLess(time.time() - started, 20)
        run = reply.json()
        self.assertEqual(run["status"], "waiting")
        [ask] = run["pending_approvals"]
        self.assertEqual(ask["decide"]["path"], f"/api/approvals/{ask['id']}/decision")
        self.decide(ask["id"], "accept")
        self.finish(run["id"])

    def test_mcp_reports_waiting_and_decides(self):
        from mcp import Client
        from mcp.client.streamable_http import streamable_http_client
        import httpx2

        flow = self.flow(single())
        token = self.admin.post("/api/auth/tokens", json={"audience": ["mcp"], "name": "approvals"}).json()["token"]

        async def call():
            async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=60) as http, \
                    Client(streamable_http_client(self.app.url + "/mcp", http_client=http)) as client:
                ran = json.loads((await client.call_tool("run_flow", {"flow": flow["id"], "input": "Note the tide", "timeout_seconds": 60})).content[0].text)
                answered = json.loads((await client.call_tool("decide_approval", {"approval_id": ran["waiting_for_approval"][0]["approval_id"], "decision": "accept"})).content[0].text)
                names = {tool.name for tool in (await client.list_tools()).tools}
                return ran, answered, names

        ran, answered, names = asyncio.run(call())
        self.assertEqual(ran["status"], "waiting")
        self.assertEqual(ran["waiting_for_approval"][0]["answer_with"], "decide_approval")
        self.assertEqual(answered["status"], "accepted")
        self.assertIn("decide_approval", names)
        self.assertEqual(self.finish(ran["run_id"])["status"], "done")

    def test_a_restart_expires_pending_requests(self):
        flow = self.flow(single())
        run = self.start(flow)
        [ask] = self.waiting(run["id"])
        self.assertGreaterEqual(approvals.recover(), 1)
        self.assertEqual(self.admin.get(f"/api/approvals/{ask['id']}").json()["status"], "expired")
        self.finish(run["id"])

    def test_waiting_runs_do_not_hold_run_slots(self):
        from backend.settings import run_workers

        flow = self.flow(single())
        waiting = [self.start(flow, f"Note number {n}") for n in range(run_workers() + 2)]
        for run in waiting:
            self.waiting(run["id"])
        plain = self.flow({"goal": "g", "nodes": [{"id": "input", "type": "input"}, {"id": "a", "type": "agent", "data": {"name": "Plain"}}, {"id": "output", "type": "output"}],
                           "edges": [{"source": "input", "target": "a"}, {"source": "a", "target": "output"}]})
        self.assertEqual(self.finish(self.start(plain, "Say hi")["id"])["status"], "done")
        for run in waiting:
            for ask in self.fetch(run["id"])["pending_approvals"]:
                self.decide(ask["id"], "reject")
            self.finish(run["id"])

    def test_the_agent_must_name_known_tools_to_ask_first(self):
        spec = single()
        spec["nodes"][1]["data"]["approval"] = {"tools": ["no_such_tool"]}
        reply = self.admin.post("/api/flows", json={"name": "Bad ask", "spec": spec})
        self.assertEqual(reply.status_code, 400)

    def test_repeating_an_answered_action_does_not_ask_again(self):
        run = self.start(self.flow(single()))
        [ask] = self.waiting(run["id"])
        self.decide(ask["id"], "accept")
        done = self.finish(run["id"])
        with db.connection() as conn:
            count = conn.execute("SELECT COUNT(*) FROM approvals WHERE root_run_id = ?", (run["id"],)).fetchone()[0]
        self.assertEqual(count, 1)
        self.assertEqual(done["status"], "done")


if __name__ == "__main__":
    unittest.main()
