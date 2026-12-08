"""Limits that keep one caller or one run from taking the whole app down."""

import time
import unittest
from unittest import mock

from starlette.requests import Request

from backend import executor
from backend.builtin_tools import calculator
from backend.security import routes
from tests import fake_openai
from tests.helpers import Server, shared_app_server
from tests.test_agentflow import login, make_user
from tests.test_approvals import agent, single


class CalculatorTests(unittest.TestCase):
    def test_huge_whole_numbers_are_refused_quickly(self):
        began = time.time()
        for expression in ("((9**1000)**1000)**1000", "(10**1000)**999", "(3**1000) * (3**1000) * (3**1000)"):
            self.assertIn("too large", calculator({"expression": expression}))
        self.assertLess(time.time() - began, 1)
        self.assertEqual(calculator({"expression": "2**10"}), "2**10 = 1024")


class ClientAddressTests(unittest.TestCase):
    def request(self, forwarded: str = "") -> Request:
        headers = [(b"x-forwarded-for", forwarded.encode())] if forwarded else []
        return Request({"type": "http", "headers": headers, "client": ("10.0.0.9", 5000)})

    def test_the_address_the_proxy_added_is_used_not_one_the_caller_wrote(self):
        self.assertEqual(routes.client_address(self.request("6.6.6.6, 203.0.113.7")), "203.0.113.7")
        self.assertEqual(routes.client_address(self.request("203.0.113.7")), "203.0.113.7")
        self.assertEqual(routes.client_address(self.request()), "10.0.0.9")
        with mock.patch.object(routes, "trusted_proxies", return_value=0):
            self.assertEqual(routes.client_address(self.request("6.6.6.6")), "10.0.0.9")


class HttpLimitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = shared_app_server()
        make_user("boss", ["admin", "ux", "api", "mcp"])
        cls.admin = login(cls.app.url, "boss")

    @classmethod
    def tearDownClass(cls):
        cls.admin.close()

    def test_bodies_over_the_limit_are_refused(self):
        reply = self.admin.post("/api/flows/validate", content=b"{" + b" " * (11 * 1024 * 1024) + b"}", headers={"Content-Type": "application/json"})
        self.assertEqual(reply.status_code, 413)

    def test_responses_carry_security_headers_and_api_answers_are_not_cached(self):
        reply = self.admin.get("/api/flows")
        self.assertEqual(reply.headers["x-content-type-options"], "nosniff")
        self.assertEqual(reply.headers["cache-control"], "no-store")
        self.assertIn("frame-ancestors", reply.headers["content-security-policy"])

    def test_health_checks_the_database(self):
        reply = self.admin.get("/api/health")
        self.assertEqual((reply.status_code, reply.json()["database"]), (200, "ok"))


class RunLimitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = shared_app_server()
        cls.fake = Server(fake_openai.app).start()
        make_user("boss", ["admin", "ux", "api", "mcp"])
        cls.admin = login(cls.app.url, "boss")
        models = {"openai": {"base_url": cls.fake.url + "/v1", "api_key": "sk-test"}, "llm": {"provider": "openai", "model": "fake-chat"}, "judge": {"provider": "same"}}
        assert cls.admin.put("/api/models", json=models).status_code == 200
        plain = single()
        plain["nodes"][1] = agent("writer", "Writer", asks=())
        cls.flow = cls.admin.post("/api/flows", json={"name": f"Limits {time.time_ns()}", "spec": plain}).json()

    @classmethod
    def tearDownClass(cls):
        cls.admin.close()
        cls.fake.stop()

    def finished(self, run_id, seconds=20) -> dict:
        deadline = time.time() + seconds
        while time.time() < deadline:
            run = self.admin.get(f"/api/runs/{run_id}").json()
            if run["status"] not in ("queued", "running", "waiting"):
                return run
            time.sleep(0.1)
        self.fail("the run did not finish")

    def test_a_run_that_works_too_long_fails_with_a_plain_reason(self):
        with mock.patch.object(executor, "run_timeout_seconds", return_value=1):
            run = self.admin.post(f"/api/flows/{self.flow['id']}/runs", json={"input": "Write it [slow]"}).json()
            began = time.time()
            done = self.finished(run["id"])
        self.assertEqual(done["status"], "failed")
        self.assertIn("AGENTFLOW_RUN_TIMEOUT_MINUTES", done["error"])
        self.assertLess(time.time() - began, 5)
        self.assertTrue(all(step["status"] != "running" for step in done["steps"]))

    def test_quality_runs_and_history_pages_survive_unjudged_and_damaged_judgements(self):
        run = self.admin.post(f"/api/flows/{self.flow['id']}/runs", json={"input": "Write it [slow]"}).json()
        time.sleep(0.5)
        self.admin.post(f"/api/runs/{run['id']}/cancel")
        from backend import db

        with db.connection() as conn:
            conn.execute("UPDATE runs SET judgement = '' WHERE id = ?", (run["id"],))
            conn.execute("UPDATE steps SET judgement = 'not json' WHERE run_id = ?", (run["id"],))
        for path in ("/api/quality?days=30", f"/api/quality?flow_id={self.flow['id']}&days=30", "/api/runs", "/api/runs?verdict=pass",
                     f"/api/flows/{self.flow['id']}/versions"):
            reply = self.admin.get(path)
            self.assertEqual(reply.status_code, 200, f"{path}: {reply.text[:200]}")
        self.assertGreaterEqual(self.admin.get("/api/quality?days=30").json()["totals"]["runs"], 1)

    def test_one_user_cannot_start_more_runs_than_their_share(self):
        make_user("busy", ["ux", "api", "mcp"])
        busy = login(self.app.url, "busy")
        try:
            flow = busy.post("/api/flows", json={"name": f"Busy {time.time_ns()}", "spec": self.flow["spec"]}).json()
            with mock.patch.object(executor, "max_active_runs_per_user", return_value=1):
                first = busy.post(f"/api/flows/{flow['id']}/runs", json={"input": "Write it [slow]"})
                self.assertEqual(first.status_code, 201)
                second = busy.post(f"/api/flows/{flow['id']}/runs", json={"input": "And another"})
                self.assertEqual(second.status_code, 429, second.text)
                self.assertIn("Retry-After", second.headers)
            busy.post(f"/api/runs/{first.json()['id']}/cancel")

        finally:
            busy.close()

if __name__ == "__main__":
    unittest.main()
