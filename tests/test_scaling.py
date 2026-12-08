"""Running many flows at once: the shared limit on model calls, thread sizing, and the capacity view."""

import threading
import time
import unittest
from unittest import mock

from backend import db, models, runslots
from tests.helpers import shared_app_server
from tests.test_agentflow import login, make_user

CFG = {
    "llm": {"provider": "openai", "model": "m", "base_url": "http://model.test/v1", "region": ""},
    "judge": {"provider": "same", "model": "", "base_url": "", "region": ""},
    "openai": {"base_url": "", "api_key": "k"},
    "bedrock": {"region": "", "access_key_id": "", "secret_access_key": "", "session_token": ""},
}


class ModelGateTests(unittest.TestCase):
    def setUp(self):
        models._gates.clear()
        models._in_use.clear()

    def test_calls_to_one_model_never_exceed_the_limit(self):
        now, peak, lock = [0], [0], threading.Lock()

        def slow_chat(*_args, **_kwargs):
            with lock:
                now[0] += 1
                peak[0] = max(peak[0], now[0])
            time.sleep(0.05)
            with lock:
                now[0] -= 1
            return {"text": "ok", "tool_calls": [], "usage": {}}

        with mock.patch.object(models, "model_concurrency", return_value=3), mock.patch.object(models.openai_compat, "chat", slow_chat):
            threads = [threading.Thread(target=models.chat, args=(CFG, "", [{"role": "user", "content": "hi"}])) for _ in range(12)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(5)
        self.assertEqual(peak[0], 3)
        self.assertEqual(models.usage()[0]["in_flight"], 0)

    def test_a_stopped_caller_gives_up_its_place_in_line(self):
        release = threading.Event()

        def stuck_chat(*_args, **_kwargs):
            release.wait(5)
            return {"text": "ok", "tool_calls": [], "usage": {}}

        with mock.patch.object(models, "model_concurrency", return_value=1), mock.patch.object(models.openai_compat, "chat", stuck_chat):
            holder = threading.Thread(target=models.chat, args=(CFG, "", []))
            holder.start()
            time.sleep(0.1)
            stop = threading.Event()
            outcome = {}

            def waiter():
                models.abandoned.set(stop)
                try:
                    models.chat(CFG, "", [])
                except models.Abandoned:
                    outcome["gave_up"] = True

            thread = threading.Thread(target=waiter)
            thread.start()
            time.sleep(0.3)
            stop.set()
            thread.join(2)
            release.set()
            holder.join(2)
        self.assertTrue(outcome.get("gave_up"))

    def test_no_limit_when_turned_off(self):
        with mock.patch.object(models, "model_concurrency", return_value=0):
            self.assertIsNone(models._gate(("openai", "x", "m")))


class SizingTests(unittest.TestCase):
    def test_many_more_threads_than_slots_so_waiting_runs_cannot_starve_others(self):
        self.assertGreaterEqual(runslots.pool_size(), runslots.run_workers() + 60)


class CapacityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = shared_app_server()
        make_user("boss", ["admin", "ux", "api", "mcp"])
        make_user("chris", ["ux", "api", "mcp"])

    def test_admins_see_capacity_and_others_do_not(self):
        admin, chris = login(self.app.url, "boss"), login(self.app.url, "chris")
        try:
            reply = admin.get("/api/capacity")
            self.assertEqual(reply.status_code, 200)
            body = reply.json()
            self.assertEqual(set(body["runs"]), {"queued", "running", "waiting"})
            self.assertIn("model_concurrency", body["limits"])
            self.assertEqual(chris.get("/api/capacity").status_code, 403)
        finally:
            admin.close()
            chris.close()


class LiveRunTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = shared_app_server()
        make_user("boss", ["admin", "ux", "api", "mcp"])
        make_user("chris", ["ux", "api", "mcp"])

    def _run(self, conn, username, status, source="ui"):
        run_id = db.new_id("run")
        conn.execute(
            "INSERT INTO runs (id, flow_id, flow_name, spec, input, status, source, username, created_at, started_at) VALUES (?, 'f_live', 'Live', '{}', 'hello', ?, ?, ?, ?, ?)",
            (run_id, status, source, username, db.now_ms(), db.now_ms() if status != "queued" else None),
        )
        return run_id

    def test_lists_runs_still_going_with_what_they_are_doing(self):
        with db.connection() as conn:
            queued = self._run(conn, "chris", "queued")
            running = self._run(conn, "boss", "running")
            child = self._run(conn, "chris", "running", source="flow")
            finished = self._run(conn, "chris", "done")
            conn.execute(
                "INSERT INTO steps (id, run_id, node_id, name, kind, status, started_at) VALUES (?, ?, 'a', 'Researcher', 'agent', 'running', ?)",
                (db.new_id("step"), running, db.now_ms()),
            )
        admin, chris = login(self.app.url, "boss"), login(self.app.url, "chris")
        try:
            body = admin.get("/api/runs/live").json()
            seen = {run["id"]: run for run in body["runs"]}
            self.assertIn(queued, seen)
            self.assertEqual(seen[running]["steps"][0]["name"], "Researcher")
            self.assertNotIn(child, seen)
            self.assertNotIn(finished, seen)
            self.assertGreaterEqual(seen[queued]["position"], 1)
            self.assertGreaterEqual(body["counts"]["running"], 1)
            mine = {run["id"] for run in chris.get("/api/runs/live").json()["runs"]}
            self.assertIn(queued, mine)
            self.assertNotIn(running, mine)
        finally:
            admin.close()
            chris.close()
            with db.connection() as conn:
                conn.execute("UPDATE runs SET status = 'cancelled' WHERE id IN (?, ?, ?)", (queued, running, child))


if __name__ == "__main__":
    unittest.main()
