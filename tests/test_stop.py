"""Stopping a run or a chat: at once, whatever it is doing."""

import time
import unittest

from backend import executor
from tests import fake_openai
from tests.helpers import Server, shared_app_server
from tests.test_agentflow import login, make_user
from tests.test_approvals import agent, single


class StopTests(unittest.TestCase):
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
        cls.flow = cls.admin.post("/api/flows", json={"name": f"Stop {time.time_ns()}", "spec": single()}).json()
        plain = single()
        plain["nodes"][1] = agent("writer", "Writer", asks=())
        cls.plain = cls.admin.post("/api/flows", json={"name": f"Plain {time.time_ns()}", "spec": plain}).json()

    @classmethod
    def tearDownClass(cls):
        cls.admin.close()
        cls.chris.close()
        cls.fake.stop()

    def start(self, text, **extra) -> dict:
        reply = self.admin.post(f"/api/flows/{self.flow['id']}/runs", json={"input": text, **extra})
        self.assertEqual(reply.status_code, 201, reply.text)
        return reply.json()

    def status(self, run_id) -> str:
        return self.admin.get(f"/api/runs/{run_id}").json()["status"]

    def until(self, run_id, status, seconds=15):
        deadline = time.time() + seconds
        while time.time() < deadline:
            if self.status(run_id) == status:
                return
            time.sleep(0.05)
        self.fail(f"run is {self.status(run_id)}, wanted {status}")

    def test_stop_ends_a_run_stuck_in_a_slow_model_call_at_once(self):
        run = self.start("Write the report [slow]")
        self.until(run["id"], "running")
        time.sleep(0.5)
        began = time.time()
        reply = self.admin.post(f"/api/runs/{run['id']}/cancel")
        self.assertEqual(reply.json()["status"], "cancelled")
        self.assertLess(time.time() - began, 3)
        stopped = self.admin.get(f"/api/runs/{run['id']}").json()
        self.assertEqual(stopped["status"], "cancelled")
        self.assertTrue(all(step["status"] != "running" for step in stopped["steps"]))
        self.assertEqual(self.admin.post(f"/api/runs/{run['id']}/cancel").json()["status"], "cancelled")

    def test_stopping_a_finished_run_changes_nothing(self):
        run = self.admin.post(f"/api/flows/{self.plain['id']}/runs", json={"input": "Note the tide times"}).json()
        self.until(run["id"], "done")
        self.assertEqual(self.admin.post(f"/api/runs/{run['id']}/cancel").json()["status"], "done")

    def test_a_queued_run_is_cancelled_straight_away_and_never_starts(self):
        flow = self.admin.get(f"/api/flows/{self.flow['id']}").json()
        run = executor.create_run(flow, "Waiting in line", "ui")
        self.assertEqual(self.admin.post(f"/api/runs/{run['id']}/cancel").json()["status"], "cancelled")
        executor.execute(run["id"])
        row = self.admin.get(f"/api/runs/{run['id']}").json()
        self.assertEqual((row["status"], row["steps"]), ("cancelled", []))
        self.assertNotIn(run["id"], executor._cancelled)

    def test_stop_everything_in_a_chat(self):
        first = self.start("First [slow]", source="ui")
        second = self.start("Second [slow]", conversation_id=first["conversation_id"])
        self.until(first["id"], "running")
        reply = self.admin.post(f"/api/conversations/{first['conversation_id']}/cancel").json()
        self.assertEqual(set(reply["stopped"]), {first["id"], second["id"]})
        self.assertEqual(reply["still_stopping"], [])
        self.assertEqual({self.status(first["id"]), self.status(second["id"])}, {"cancelled"})

    def test_stop_all_for_a_flow_only_touches_the_callers_runs(self):
        mine = self.start("Mine [slow]")
        own = self.chris.post("/api/flows", json={"name": f"Chris {time.time_ns()}", "spec": single()}).json()
        theirs = self.chris.post(f"/api/flows/{own['id']}/runs", json={"input": "Theirs [slow]"})
        self.assertEqual(theirs.status_code, 201, theirs.text)
        self.until(mine["id"], "running")
        reply = self.admin.post("/api/runs/cancel", json={}).json()
        self.assertIn(mine["id"], reply["stopped"])
        self.assertNotIn(theirs.json()["id"], reply["stopped"])
        self.assertEqual(self.chris.post(f"/api/runs/{theirs.json()['id']}/cancel").json()["status"], "cancelled")

    def test_stop_while_waiting_for_an_answer(self):
        run = self.start("Note the tide times")
        self.until(run["id"], "waiting")
        self.assertEqual(self.admin.post(f"/api/runs/{run['id']}/cancel").json()["status"], "cancelled")
        self.assertEqual(self.admin.get("/api/approvals/count").json()["pending"], 0)

    def test_someone_else_cannot_stop_a_run(self):
        run = self.start("Private [slow]")
        self.until(run["id"], "running")
        self.assertIn(self.chris.post(f"/api/runs/{run['id']}/cancel").status_code, (403, 404))
        self.assertEqual(self.status(run["id"]), "running")
        self.admin.post(f"/api/runs/{run['id']}/cancel")

    def test_deleting_a_chat_stops_its_runs(self):
        run = self.start("Going away [slow]", source="ui")
        self.until(run["id"], "running")
        self.assertEqual(self.admin.delete(f"/api/conversations/{run['conversation_id']}").status_code, 204)
        self.until(run["id"], "cancelled")


if __name__ == "__main__":
    unittest.main()
