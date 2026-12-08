"""Running many flows at once: the shared limit on model calls, thread sizing, and the capacity view."""

import threading
import time
import unittest
from unittest import mock

from backend import models, runslots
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


if __name__ == "__main__":
    unittest.main()
