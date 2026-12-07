"""Approval checks: a stage in the flow where a person looks at the work before it moves on."""

import time
import unittest

from backend import db
from tests import fake_openai
from tests.helpers import Server, shared_app_server
from tests.test_agentflow import login, make_user


def plain(node_id, name):
    return {"id": node_id, "type": "agent", "data": {"name": name, "role": f"{name} role", "instructions": f"Do the {name} part."}}


def check(node_id="check", name="Check the draft", prompt="Is this fit to send?"):
    return {"id": node_id, "type": "approval", "data": {"name": name, "prompt": prompt}}


def spec(**policy):
    nodes = [{"id": "input", "type": "input"}, plain("writer", "Writer"), check(), plain("editor", "Editor"), {"id": "output", "type": "output"}]
    edges = [("input", "writer"), ("writer", "check"), ("check", "editor"), ("editor", "output")]
    return {"goal": "Send a good note", "approval_policy": policy, "nodes": nodes, "edges": [{"source": a, "target": b} for a, b in edges]}


class CheckpointTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = shared_app_server()
        cls.fake = Server(fake_openai.app).start()
        make_user("boss", ["admin", "ux", "api", "mcp"])
        cls.admin = login(cls.app.url, "boss")
        models = {"openai": {"base_url": cls.fake.url + "/v1", "api_key": "sk-test"}, "llm": {"provider": "openai", "model": "fake-chat"}, "judge": {"provider": "same"}}
        assert cls.admin.put("/api/models", json=models).status_code == 200

    @classmethod
    def tearDownClass(cls):
        cls.admin.close()
        cls.fake.stop()

    def flow(self, body=None) -> dict:
        reply = self.admin.post("/api/flows", json={"name": f"Check {time.time_ns()}", "spec": body or spec()})
        self.assertEqual(reply.status_code, 201, reply.text)
        return reply.json()

    def start(self, flow, text="Tell the team the launch moved") -> dict:
        return self.admin.post(f"/api/flows/{flow['id']}/runs", json={"input": text}).json()

    def until(self, run_id, statuses, seconds=20) -> dict:
        deadline = time.time() + seconds
        while time.time() < deadline:
            run = self.admin.get(f"/api/runs/{run_id}").json()
            if run["status"] in statuses:
                return run
            time.sleep(0.1)
        self.fail(f"run stayed {run['status']}")

    def ask(self, run_id) -> dict:
        [ask] = self.until(run_id, ("waiting",))["pending_approvals"]
        return ask

    def decide(self, approval_id, decision, **extra):
        return self.admin.post(f"/api/approvals/{approval_id}/decision", json={"decision": decision, **extra})

    def steps(self, run, name):
        return [step for step in run["steps"] if step["name"] == name]

    def test_the_flow_stops_at_the_check_and_carries_on_when_accepted(self):
        run = self.start(self.flow())
        ask = self.ask(run["id"])
        self.assertEqual(ask["tool"]["ref"], "checkpoint:check")
        self.assertEqual(ask["impact"], "checkpoint")
        self.assertIn("Is this fit to send?", ask["summary"])
        self.assertIn("Writer", ask["arguments"]["output"])
        self.assertEqual(self.steps(self.admin.get(f"/api/runs/{run['id']}").json(), "Editor"), [])
        self.assertEqual(self.decide(ask["id"], "accept").status_code, 200)
        done = self.until(run["id"], ("done",))
        self.assertEqual(done["outcome"], "")
        self.assertEqual(self.steps(done, "Check the draft")[0]["kind"], "checkpoint")
        self.assertEqual(len(self.steps(done, "Editor")), 1)

    def test_the_person_can_edit_the_work_before_it_moves_on(self):
        run = self.start(self.flow())
        ask = self.ask(run["id"])
        self.assertEqual(self.decide(ask["id"], "review", edits={"output": "EDITED BY A PERSON"}).status_code, 200)
        done = self.until(run["id"], ("done",))
        self.assertIn("EDITED BY A PERSON", self.steps(done, "Editor")[0]["input"])

    def test_review_sends_it_back_for_changes_and_asks_again_at_most_twice(self):
        run = self.start(self.flow())
        first = self.ask(run["id"])
        self.assertEqual(self.decide(first["id"], "review", note="Make it friendlier").status_code, 200)
        deadline = time.time() + 20
        second = first
        while second["id"] == first["id"] and time.time() < deadline:
            time.sleep(0.1)
            pending = self.admin.get(f"/api/runs/{run['id']}").json()["pending_approvals"]
            second = pending[0] if pending else first
        self.assertNotEqual(second["id"], first["id"])
        self.assertEqual(second["revision"], 1)
        self.assertEqual(self.decide(second["id"], "accept").status_code, 200)
        self.assertEqual(self.until(run["id"], ("done",))["outcome"], "")

    def test_reject_ends_with_a_plain_statement_of_what_is_left(self):
        run = self.start(self.flow())
        self.assertEqual(self.decide(self.ask(run["id"])["id"], "reject", note="Wrong tone").status_code, 200)
        done = self.until(run["id"], ("done",))
        self.assertEqual(done["outcome"], "partial")
        self.assertIn('Stopped at "Check the draft"', done["output"])
        self.assertIn("rejected: Wrong tone", done["output"])
        self.assertIn("Still to do: Editor", done["output"])
        self.assertEqual(self.steps(done, "Editor"), [])

    def test_no_answer_counts_as_no(self):
        run = self.start(self.flow())
        ask = self.ask(run["id"])
        with db.connection() as conn:
            conn.execute("UPDATE approvals SET expires_at = 1 WHERE id = ?", (ask["id"],))
        done = self.until(run["id"], ("done",))
        self.assertEqual(done["outcome"], "partial")
        self.assertIn("nobody answered in time", done["output"])

    def test_always_accept_lets_later_runs_through_the_same_check(self):
        flow = self.flow()
        run = self.start(flow)
        ask = self.ask(run["id"])
        self.assertEqual(self.decide(ask["id"], "always_accept", scope="tool").status_code, 200)
        self.until(run["id"], ("done",))
        again = self.start(flow)
        done = self.until(again["id"], ("done", "waiting"))
        self.assertEqual(done["status"], "done")

    def test_another_branch_carries_on_when_one_is_not_approved(self):
        body = {
            "goal": "Two ways", "nodes": [{"id": "input", "type": "input"}, plain("a", "Alpha"), check(), plain("b", "Beta"), {"id": "output", "type": "output"}],
            "edges": [{"source": s, "target": t} for s, t in (("input", "a"), ("a", "check"), ("check", "output"), ("input", "b"), ("b", "output"))],
        }
        run = self.start(self.flow(body))
        self.decide(self.ask(run["id"])["id"], "reject")
        done = self.until(run["id"], ("done",))
        self.assertEqual(done["outcome"], "partial")
        self.assertIn("Beta", done["output"])
        self.assertIn('"Check the draft" was not approved', done["output"])

    def test_a_check_must_sit_between_steps(self):
        body = spec()
        body["edges"] = [e for e in body["edges"] if e["target"] != "editor"] + [{"source": "writer", "target": "editor"}]
        reply = self.admin.post("/api/flows", json={"name": "Dangling check", "spec": body})
        self.assertEqual(reply.status_code, 400)
        self.assertIn("sits between steps", reply.text)

    def test_versions_and_export_know_about_checks(self):
        flow = self.flow()
        self.assertEqual([n["type"] for n in flow["spec"]["nodes"]].count("approval"), 1)
        edited = spec()
        edited["nodes"][2]["data"]["prompt"] = "Is it kind?"
        reply = self.admin.put(f"/api/flows/{flow['id']}", json={"spec": edited})
        self.assertEqual(reply.status_code, 200, reply.text)
        exported = self.admin.get(f"/api/flows/{flow['id']}/export").json()
        self.assertIn("approval", {n["type"] for n in exported["flow"]["spec"]["nodes"]})


if __name__ == "__main__":
    unittest.main()
