"""Where a request may come from: the UX, the API or MCP. Each flow chooses; a refused request never starts a run."""

import asyncio
import httpx
import json
import time
import unittest

import httpx as httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from backend import flowspec, versions
from tests import fake_openai
from tests.helpers import Server, shared_app_server
from tests.test_agentflow import login, make_user
from tests.test_approvals import single


def with_channels(channels=None):
    spec = single()
    spec["nodes"][1]["data"]["approval"] = {"tools": []}
    if channels is not None:
        spec["nodes"][0]["data"] = {"label": "Request", "channels": channels}
    return spec


class ChannelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = shared_app_server()
        cls.fake = Server(fake_openai.app).start()
        make_user("boss", ["admin", "ux", "api", "mcp"])
        cls.admin = login(cls.app.url, "boss")
        models = {"openai": {"base_url": cls.fake.url + "/v1", "api_key": "sk-test"}, "llm": {"provider": "openai", "model": "fake-chat"}, "judge": {"provider": "same"}}
        assert cls.admin.put("/api/models", json=models).status_code == 200
        cls.api_token = cls.admin.post("/api/auth/tokens", json={"audience": ["api"], "username": "boss", "name": "robot"}).json()["token"]
        cls.mcp_token = cls.admin.post("/api/auth/tokens", json={"audience": ["mcp"], "name": "client"}).json()["token"]
        cls.robot = httpx.Client(base_url=cls.app.url, headers={"Authorization": f"Bearer {cls.api_token}"}, timeout=60)

    @classmethod
    def tearDownClass(cls):
        cls.robot.close()
        cls.admin.close()
        cls.fake.stop()

    def flow(self, channels=None, name="Channels") -> dict:
        reply = self.admin.post("/api/flows", json={"name": f"{name} {time.time_ns()}", "spec": with_channels(channels)})
        self.assertEqual(reply.status_code, 201, reply.text)
        return reply.json()

    def ask(self, flow, client, text="Note the tide times"):
        return client.post(f"/api/flows/{flow['id']}/runs", json={"input": text, "wait": True})

    def mcp_run(self, flow_name: str):
        async def call():
            async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {self.mcp_token}"}, timeout=60) as http, \
                    Client(streamable_http_client(self.app.url + "/mcp", http_client=http)) as client:
                listed = await client.call_tool("list_flows", {})
                ran = await client.call_tool("run_flow", {"flow": flow_name, "input": "Note the tide times"})
                return listed, ran

        return asyncio.run(call())

    def test_a_new_flow_takes_all_three_ways_by_default(self):
        flow = self.flow()
        self.assertEqual(flowspec.accepted_channels(flow["spec"]), ["ux", "api", "mcp", "schedule"])
        self.assertEqual(self.ask(flow, self.robot).status_code, 201)

    def test_the_api_is_refused_when_it_is_switched_off(self):
        flow = self.flow(["ux", "mcp"])
        reply = self.ask(flow, self.robot)
        self.assertEqual(reply.status_code, 400)
        self.assertIn("does not take requests from API", reply.text)
        self.assertIn("UX and MCP only", reply.text)

    def test_the_web_app_is_refused_when_it_is_switched_off(self):
        flow = self.flow(["api"])
        reply = self.ask(flow, self.admin)
        self.assertEqual(reply.status_code, 400)
        self.assertIn("does not take requests from UX", reply.text)

    def test_api_requests_work_when_the_api_is_on(self):
        flow = self.flow(["api"])
        reply = self.ask(flow, self.robot)
        self.assertEqual(reply.status_code, 201, reply.text)
        self.assertEqual(reply.json()["status"], "done")

    def test_mcp_requests_are_refused_and_hidden_when_mcp_is_off(self):
        flow = self.flow(["ux", "api"], name="No MCP")
        listed, ran = self.mcp_run(flow["name"])
        self.assertNotIn(flow["name"], listed.content[0].text)
        self.assertTrue(ran.is_error)
        self.assertIn("does not take requests from MCP", ran.content[0].text)

    def test_mcp_runs_work_when_mcp_is_on(self):
        flow = self.flow(["mcp"], name="MCP only")
        listed, ran = self.mcp_run(flow["name"])
        self.assertIn(flow["name"], listed.content[0].text)
        self.assertFalse(ran.is_error)
        self.assertEqual(json.loads(ran.content[0].text)["status"], "done")

    def test_the_request_is_refused_before_a_conversation_is_made(self):
        flow = self.flow(["api"], name="Chat check")
        before = len(self.admin.get(f"/api/flows/{flow['id']}/conversations").json()["conversations"])
        self.assertEqual(self.admin.post(f"/api/flows/{flow['id']}/runs", json={"input": "hi", "source": "ui"}).status_code, 400)
        self.assertEqual(len(self.admin.get(f"/api/flows/{flow['id']}/conversations").json()["conversations"]), before)

    def test_a_request_cannot_claim_to_come_from_another_way(self):
        flow = self.flow(["api"], name="No spoofing")
        reply = self.admin.post(f"/api/flows/{flow['id']}/runs", json={"input": "hi", "source": "api", "wait": True})
        self.assertEqual(reply.status_code, 400, "a web session cannot pass itself off as an API call")
        self.assertEqual(self.ask(flow, self.robot).status_code, 201)

    def test_flows_calling_flows_are_not_requests(self):
        from backend import executor

        helper = self.flow(["mcp"], name="Helper")
        flow = self.flow(["api"], name="Caller")
        self.assertIsNone(executor.check_channel(helper, "flow"))
        with self.assertRaises(Exception):
            executor.check_channel(flow, "ui")

    def schedule(self, flow, text="Tides"):
        return self.admin.post("/api/schedules", json={"flow_id": flow["id"], "name": "Tides", "cron": "0 7 * * *", "timezone": "UTC", "input": text})

    def test_schedules_are_refused_when_the_flow_does_not_take_them(self):
        flow = self.flow(["ux", "api", "mcp"], name="No schedules")
        reply = self.schedule(flow)
        self.assertEqual(reply.status_code, 400, reply.text)
        self.assertIn("does not take requests from schedules", reply.text)

    def test_schedules_work_when_the_flow_takes_them(self):
        flow = self.flow(["schedule"], name="Scheduled only")
        reply = self.schedule(flow)
        self.assertEqual(reply.status_code, 201, reply.text)
        from backend import executor

        with self.assertRaisesRegex(Exception, "does not take requests from UX"):
            executor.create_run(flow, "Tides", "ui")

    def test_a_flow_must_keep_one_way_on(self):
        spec = with_channels([])
        reply = self.admin.post("/api/flows", json={"name": f"None on {time.time_ns()}", "spec": spec})
        self.assertEqual(reply.status_code, 400)
        self.assertIn("at least one way", reply.text)

    def test_unknown_ways_are_refused(self):
        reply = self.admin.post("/api/flows", json={"name": f"Bad {time.time_ns()}", "spec": with_channels(["sms"])})
        self.assertEqual(reply.status_code, 400)

    def test_changing_the_ways_is_a_version_change_with_a_plain_sentence(self):
        flow = self.flow(["ux", "api", "mcp"], name="Versioned")
        edited = with_channels(["mcp"])
        reply = self.admin.put(f"/api/flows/{flow['id']}", json={"spec": edited})
        self.assertEqual(reply.status_code, 200, reply.text)
        self.assertEqual(reply.json()["version"], flow["version"] + 1)
        sentences = versions.diff(flow["spec"], "", reply.json()["spec"], "")
        self.assertIn("Requests now accepted from MCP.", sentences)
        without_mcp = flowspec.normalise(with_channels(["ux", "api", "schedule"]))
        self.assertIn("Requests now accepted from UX, API and schedules.", versions.diff(flowspec.normalise(with_channels(None)), "", without_mcp, ""))
        self.assertFalse(any("Renamed input" in line for line in sentences))

    def test_the_default_is_not_stored_as_a_change(self):
        implicit = flowspec.normalise(with_channels(None))
        explicit = flowspec.normalise(with_channels(["ux", "api", "mcp", "schedule"]))
        self.assertEqual(versions.functional(implicit), versions.functional(explicit))


if __name__ == "__main__":
    unittest.main()
