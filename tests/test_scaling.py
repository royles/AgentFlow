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


class SlotTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(runslots, "_capacity", 1)
        patcher.start()
        self.addCleanup(patcher.stop)

    def start(self, target, *args) -> threading.Thread:
        thread = threading.Thread(target=target, args=args, daemon=True)
        thread.start()
        time.sleep(0.1)
        return thread

    def test_two_branches_answered_while_slots_are_full_do_not_leak_a_slot(self):
        runslots.enter("x")
        runslots.pause("x")
        runslots.enter("y")
        first = self.start(runslots.resume, "x")
        runslots.pause("x")
        second = self.start(runslots.resume, "x")
        runslots.leave("y")
        first.join(2)
        second.join(2)
        runslots.leave("x")
        self.assertEqual(runslots.stats()["working"], 0)
        nxt = self.start(runslots.enter, "z")
        nxt.join(2)
        self.assertFalse(nxt.is_alive(), "a new run could not start after every run had ended")
        runslots.leave("z")

    def test_many_branches_waiting_and_resuming_always_give_every_slot_back(self):
        def run(run_id):
            runslots.enter(run_id)
            branches = [threading.Thread(target=lambda: [runslots.pause(run_id), time.sleep(0.01), runslots.resume(run_id)]) for _ in range(4)]
            for branch in branches:
                branch.start()
            for branch in branches:
                branch.join(10)
            runslots.leave(run_id)

        with mock.patch.object(runslots, "_capacity", 3):
            threads = [threading.Thread(target=run, args=(f"r{index}",)) for index in range(30)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(20)
        self.assertEqual(runslots.stats()["working"], 0)
        self.assertEqual(runslots.holders(), [])

    def test_an_answered_run_goes_ahead_of_runs_not_started_yet(self):
        order = []
        runslots.enter("a")
        runslots.pause("a")
        runslots.enter("b")
        resumed = self.start(lambda: (runslots.resume("a"), order.append("a")))
        queued = self.start(lambda: (runslots.enter("c"), order.append("c")))
        runslots.leave("b")
        resumed.join(2)
        runslots.leave("a")
        queued.join(2)
        runslots.leave("c")
        self.assertEqual(order, ["a", "c"])


class StopTests(unittest.TestCase):
    def test_a_sub_flow_stops_when_its_parent_stops_waiting_for_it(self):
        from backend import executor

        stop = threading.Event()
        token = models.abandoned.set(stop)
        try:
            ctx = executor.RunContext({"id": "child", "spec": {"nodes": []}, "flow_name": "f", "flow_id": "f", "username": "", "source": "flow", "input": ""}, {}, [])
        finally:
            models.abandoned.reset(token)
        ctx.check()
        stop.set()
        with self.assertRaises(executor.Cancelled):
            ctx.check()


class WaitingTests(unittest.TestCase):
    def test_waiting_for_a_run_holds_no_server_thread(self):
        """Callers that wait on runs taking minutes must not use up the threads every page request needs."""
        import asyncio

        from backend import runs

        statuses = iter(["queued", "running", "running", "done"])
        started, in_thread, peak = [], [0], [0]

        def counted(func):
            def wrapper(*args, **kwargs):
                in_thread[0] += 1
                peak[0] = max(peak[0], in_thread[0])
                try:
                    return func(*args, **kwargs)
                finally:
                    in_thread[0] -= 1
            return wrapper

        with mock.patch.object(runs, "start", counted(lambda flow, payload, source: started.append(payload) or {"id": "r"})), \
                mock.patch.object(runs, "_status", counted(lambda _run_id: next(statuses))), \
                mock.patch.object(runs, "get_run", counted(lambda run_id: {"id": run_id, "status": "done"})), \
                mock.patch.object(runs.asyncio, "sleep", mock.AsyncMock()):

            async def main():
                ticks = []
                async def other():
                    for _ in range(3):
                        ticks.append(in_thread[0])
                        await asyncio.sleep(0)
                result, _ = await asyncio.gather(runs.start_and_wait("f", {"input": "x", "wait": True}, "api"), other())
                return result, ticks

            result, ticks = asyncio.run(main())
        self.assertEqual(result["status"], "done")
        self.assertFalse(started[0]["wait"])
        self.assertEqual(peak[0], 1)
        self.assertTrue(all(value == 0 for value in ticks), "the event loop was blocked while the run was awaited")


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
