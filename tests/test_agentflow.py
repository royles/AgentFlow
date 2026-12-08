"""Flow rules, tools, cron, and the whole app over HTTP and MCP with a fake tool-calling model."""

import asyncio
import json
import os
import tempfile
import time
import unittest
from contextlib import closing
from datetime import datetime
from zoneinfo import ZoneInfo

os.environ["AGENTFLOW_DATA_DIR"] = tempfile.mkdtemp(prefix="agentflow-test-")
os.environ["AGENTFLOW_AUTH"] = "on"
os.environ["AGENTFLOW_SCHEDULER"] = "off"
os.environ["AGENTFLOW_NOTIFY_LISTENERS"] = "off"

import httpx

from backend import cron, db, flowspec, schedules, templates
from backend.builtin_tools import calculator, http_fetch
from backend.errors import BadRequest
from backend.security import store
from tests import fake_openai
from tests.helpers import Server, shared_app_server

PASSWORD = "correct horse battery"


def make_user(name: str, roles: list[str]) -> None:
    if store.get_user(name) is None:
        store.create_user(name, PASSWORD, roles)


def login(base: str, name: str) -> httpx.Client:
    client = httpx.Client(base_url=base, timeout=60)
    reply = client.post("/api/auth/login", json={"username": name, "password": PASSWORD})
    assert reply.status_code == 200, reply.text
    client.headers["X-CSRF-Token"] = reply.json()["csrf"]
    return client


class SpecTests(unittest.TestCase):
    def spec(self, nodes, edges):
        return {"goal": "g", "nodes": [{"id": "input", "type": "input"}, {"id": "output", "type": "output"}, *nodes], "edges": edges}

    def agent(self, node_id, **data):
        return {"id": node_id, "type": "agent", "data": {"name": node_id, **data}}

    def test_every_template_is_valid(self):
        for template in templates.list_templates():
            flowspec.normalise(template["spec"])

    def test_loops_are_refused(self):
        spec = self.spec([self.agent("a"), self.agent("b")],
                         [{"source": "input", "target": "a"}, {"source": "a", "target": "b"}, {"source": "b", "target": "a"}, {"source": "b", "target": "output"}])
        with self.assertRaisesRegex(BadRequest, "loop"):
            flowspec.normalise(spec)

    def test_router_needs_distinct_labels(self):
        spec = self.spec([self.agent("r", router=True), self.agent("a"), self.agent("b")],
                         [{"source": "input", "target": "r"}, {"source": "r", "target": "a", "label": "x"}, {"source": "r", "target": "b", "label": "x"},
                          {"source": "a", "target": "output"}, {"source": "b", "target": "output"}])
        with self.assertRaisesRegex(BadRequest, "different label"):
            flowspec.normalise(spec)

    def test_unconnected_agent_must_be_a_collaborator(self):
        edges = [{"source": "input", "target": "a"}, {"source": "a", "target": "output"}]
        with self.assertRaisesRegex(BadRequest, "not connected"):
            flowspec.normalise(self.spec([self.agent("a"), self.agent("helper")], edges))
        flowspec.normalise(self.spec([self.agent("a", collaborators=["helper"]), self.agent("helper")], edges))

    def test_unknown_tools_are_refused(self):
        spec = self.spec([self.agent("a", tools=["rm_rf"])], [{"source": "input", "target": "a"}, {"source": "a", "target": "output"}])
        with self.assertRaisesRegex(BadRequest, "unknown tool"):
            flowspec.normalise(spec)

    def test_layout_places_parallel_agents_in_one_column(self):
        spec = flowspec.layout(flowspec.normalise(templates.TEMPLATES[2]["spec"]))
        xs = {node["id"]: node["position"]["x"] for node in spec["nodes"]}
        self.assertEqual(xs["optimist"], xs["skeptic"])
        self.assertLess(xs["optimist"], xs["synth"])


class ToolAndCronTests(unittest.TestCase):
    def test_calculator_is_exact_and_safe(self):
        self.assertEqual(calculator({"expression": "2 ** 10 + sqrt(16)"}), "2 ** 10 + sqrt(16) = 1028")
        self.assertIn("Error", calculator({"expression": "__import__('os').system('id')"}))
        self.assertIn("Error", calculator({"expression": "9 ** 9999"}))

    def test_http_fetch_refuses_private_networks(self):
        self.assertIn("private network", http_fetch({"url": "http://127.0.0.1:1/"}))
        self.assertIn("private network", http_fetch({"url": "http://169.254.169.254/latest/meta-data"}))

    def test_cron_weekdays_and_steps(self):
        start = datetime(2026, 12, 4, 16, 3, tzinfo=ZoneInfo("Europe/London"))  # a Friday
        times = cron.next_times("0 9 * * mon-fri", "Europe/London", 2, after=start)
        self.assertEqual([t.strftime("%a %H:%M") for t in times], ["Mon 09:00", "Tue 09:00"])
        self.assertEqual(cron.next_times("*/15 * * * *", "UTC", 1, after=datetime(2026, 1, 1, 10, 7, tzinfo=ZoneInfo("UTC")))[0].minute, 15)
        self.assertEqual(cron.Cron("@daily").expression, "0 0 * * *")
        with self.assertRaises(BadRequest):
            cron.Cron("61 * * * *")


class AppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = shared_app_server()
        cls.fake = Server(fake_openai.app).start()
        make_user("boss", ["admin", "ux", "api", "mcp"])
        make_user("chris", ["ux", "api", "mcp"])
        make_user("robot", ["api"])
        cls.admin = login(cls.app.url, "boss")
        models = {"openai": {"base_url": cls.fake.url + "/v1", "api_key": "sk-test"},
                  "llm": {"provider": "openai", "model": "fake-chat"}, "judge": {"provider": "same"}}
        assert cls.admin.put("/api/models", json=models).status_code == 200

    @classmethod
    def tearDownClass(cls):
        cls.admin.close()
        cls.fake.stop()

    def setUp(self):
        fake_openai.judge_replies.clear()

    def flow(self, template: str, client=None, **extra) -> dict:
        reply = (client or self.admin).post("/api/flows", json={"template": template, **extra})
        self.assertEqual(reply.status_code, 201, reply.text)
        return reply.json()

    def run_flow(self, flow_id: str, text: str, client=None, **extra) -> dict:
        reply = (client or self.admin).post(f"/api/flows/{flow_id}/runs", json={"input": text, "wait": True, "wait_for_judge": True, **extra})
        self.assertEqual(reply.status_code, 201, reply.text)
        return reply.json()

    def test_assistant_calls_the_calculator_and_is_judged(self):
        run = self.run_flow(self.flow("assistant")["id"], "What is 1250 * 0.2 + 4?")
        self.assertEqual(run["status"], "done", run["error"])
        step = run["steps"][0]
        self.assertEqual(step["tool_calls"][0]["name"], "calculator")
        self.assertIn("= 254", step["tool_calls"][0]["result"])
        self.assertIn("254", run["output"])
        self.assertEqual(step["judgement"]["verdict"], "pass")
        self.assertEqual(set(step["judgement"]["scores"]), {"goal_alignment", "intent_fidelity", "role_adherence", "quality"})
        self.assertEqual(run["judgement"]["verdict"], "pass")
        judged = [json.dumps(c["body"]) for c in fake_openai.calls if "impartial judge" in json.dumps(c["body"])]
        step_prompt = next(body for body in judged if "1250 * 0.2 + 4" in body and "<actions>" in body)
        self.assertIn('calculator({\\"expression\\": \\"1250 * 0.2 + 4\\"})', step_prompt)

    def test_trace_counts_tokens_sent_and_received(self):
        run = self.run_flow(self.flow("assistant")["id"], "What is 6 * 7?")
        self.assertEqual(run["status"], "done", run["error"])
        step = run["steps"][0]
        turns = step["thoughts"]["timing"]["model_turns"]
        self.assertGreaterEqual(len(turns), 2)
        for turn in turns:
            self.assertEqual((turn["tokens_in"], turn["tokens_out"]), (12, 8))
            self.assertIn("first_token_ms", turn)
        self.assertEqual(step["tokens_in"], sum(turn["tokens_in"] for turn in turns))
        self.assertEqual(step["tokens_out"], sum(turn["tokens_out"] for turn in turns))
        self.assertEqual(step["judgement"]["tokens"], {"input": 12, "output": 8})
        self.assertEqual(run["judgement"]["tokens"], {"input": 12, "output": 8})

    def test_pipeline_passes_work_along(self):
        run = self.run_flow(self.flow("pipeline")["id"], "Write about tides")
        self.assertEqual([s["name"] for s in run["steps"]], ["Researcher", "Writer", "Editor"])
        writer_input = run["steps"][1]["input"]
        self.assertIn('<work_from agent="Researcher"', writer_input)
        self.assertTrue(run["output"].startswith("Editor:"))

    def test_parallel_agents_join_at_the_synthesiser(self):
        run = self.run_flow(self.flow("panel")["id"], "Should we move to a four-day week?")
        names = [s["name"] for s in run["steps"]]
        self.assertEqual(names[-1], "Synthesiser")
        self.assertEqual(set(names[:3]), {"Advocate", "Skeptic", "Analyst"})
        for agent in ("Advocate", "Skeptic", "Analyst"):
            self.assertIn(f'agent="{agent}"', run["steps"][-1]["input"])

    def test_router_runs_only_the_chosen_branch(self):
        run = self.run_flow(self.flow("router")["id"], "I have a billing question about an invoice")
        self.assertEqual([s["name"] for s in run["steps"]], ["Triage", "Billing specialist"])
        self.assertEqual(run["steps"][0]["route"], "billing")

    def test_supervisor_consults_specialists_as_tools(self):
        run = self.run_flow(self.flow("supervisor")["id"], "Research tides and compute 3 * 7")
        supervisor = next(s for s in run["steps"] if s["name"] == "Supervisor")
        helpers = [s for s in run["steps"] if s["kind"] == "collaborator"]
        self.assertEqual({s["name"] for s in helpers}, {"Researcher", "Quant"})
        self.assertTrue(all(s["parent_id"] == supervisor["id"] for s in helpers))
        self.assertEqual({c["name"] for c in supervisor["tool_calls"]}, {"ask_researcher", "ask_quant"})

    def test_gate_retries_with_the_judges_feedback(self):
        fail = {"goal_alignment": 2, "intent_fidelity": 3, "role_adherence": 3, "quality": 2, "verdict": "fail",
                "reason": "Too long.", "concerns": ["ignores length"], "feedback": "Keep it to one line."}
        fake_openai.judge_replies.append(json.dumps(fail))
        run = self.run_flow(self.flow("gated")["id"], "A one-line poem about rain")
        writer = [s for s in run["steps"] if s["name"] == "Writer"]
        self.assertEqual([s["attempt"] for s in writer], [1, 2])
        self.assertFalse(writer[0]["judgement"]["gate"]["passed"])
        self.assertTrue(writer[1]["judgement"]["gate"]["passed"])
        self.assertIn("Keep it to one line.", writer[1]["input"])

    def test_intent_failure_is_always_a_fail(self):
        drift = {"goal_alignment": 5, "intent_fidelity": 1, "role_adherence": 5, "quality": 5, "verdict": "pass", "reason": "Did something else."}
        fake_openai.judge_replies.append(json.dumps(drift))
        run = self.run_flow(self.flow("assistant")["id"], "Hello there")
        self.assertEqual(run["steps"][0]["judgement"]["verdict"], "fail")

    def test_chat_keeps_the_conversation(self):
        flow = self.flow("assistant")
        first = self.run_flow(flow["id"], "My name is Ada", source="ui")
        self.assertTrue(first["conversation_id"])
        second = self.run_flow(flow["id"], "What is my name?", conversation_id=first["conversation_id"])
        self.assertIn("<conversation_so_far>", second["steps"][0]["input"])
        self.assertIn("My name is Ada", second["steps"][0]["input"])
        chats = self.admin.get(f"/api/flows/{flow['id']}/conversations").json()["conversations"]
        self.assertEqual(chats[0]["turns"], 2)

    def test_feedback_and_quality(self):
        flow = self.flow("assistant")
        run = self.run_flow(flow["id"], "What is 2 + 2?")
        self.assertEqual(self.admin.post(f"/api/runs/{run['id']}/feedback", json={"rating": "up"}).json()["rating"], "up")
        quality = self.admin.get("/api/quality", params={"flow_id": flow["id"]}).json()
        self.assertEqual(quality["totals"]["up"], 1)
        self.assertEqual(quality["agents"][0]["name"], "Assistant")

    def test_schedule_runs_as_its_owner(self):
        chris = login(self.app.url, "chris")
        flow = self.flow("assistant", client=chris)
        reply = chris.post("/api/schedules", json={"flow_id": flow["id"], "cron": "0 9 * * mon-fri", "timezone": "Europe/London", "input": "Daily 2 + 3"})
        self.assertEqual(reply.status_code, 201, reply.text)
        schedule = reply.json()
        with db.connection() as conn:
            conn.execute("UPDATE schedules SET next_run_at = 0 WHERE id = ?", (schedule["id"],))
        self.assertEqual(schedules.tick(), 1)
        run_id = chris.get("/api/schedules").json()["schedules"][0]["last_run_id"]
        for _ in range(100):
            run = chris.get(f"/api/runs/{run_id}").json()
            if run["status"] not in ("queued", "running"):
                break
            time.sleep(0.1)
        self.assertEqual((run["status"], run["source"], run["username"]), ("done", "schedule", "chris"))
        preview = chris.get("/api/schedules/preview", params={"cron": "@hourly"}).json()
        self.assertEqual(len(preview["next"]), 5)
        chris.close()

    def test_private_flows_and_admin_pages(self):
        chris = login(self.app.url, "chris")
        mine = self.flow("assistant", client=chris, name="Chris only")
        make_user("dana", ["ux"])
        dana = login(self.app.url, "dana")
        self.assertEqual(dana.get(f"/api/flows/{mine['id']}").status_code, 404)
        self.assertEqual(dana.put("/api/models", json={}).status_code, 403)
        self.assertEqual(dana.post("/api/mcp-servers", json={"name": "x", "url": "https://x"}).status_code, 403)
        chris.patch(f"/api/flows/{mine['id']}", json={"visibility": "public"})
        self.assertEqual(dana.get(f"/api/flows/{mine['id']}").status_code, 200)
        self.assertEqual(dana.patch(f"/api/flows/{mine['id']}", json={"name": "Mine now"}).status_code, 403)
        chris.close()
        dana.close()

    def test_api_token_runs_a_flow(self):
        flow = self.flow("assistant", visibility="public")
        token = self.admin.post("/api/auth/tokens", json={"audience": ["api"], "username": "robot", "name": "ci"}).json()["token"]
        with httpx.Client(base_url=self.app.url, headers={"Authorization": f"Bearer {token}"}, timeout=60) as robot:
            reply = robot.post(f"/api/flows/{flow['id']}/runs", json={"input": "What is 5 * 5?", "wait": True})
            self.assertEqual(reply.json()["status"], "done")
            self.assertEqual(reply.json()["source"], "api")
            self.assertEqual(robot.get("/api/runs").status_code, 200)
            self.assertEqual(robot.get("/api/auth/users").status_code, 403)

    def test_draft_from_a_description(self):
        draft = self.admin.post("/api/flows/draft", json={"description": "Plan a weekend trip within a budget"}).json()
        self.assertEqual(draft["name"], "Trip planner")
        self.assertEqual(len(flowspec.agent_nodes(draft["spec"])), 2)

    def test_mcp_endpoint_and_mcp_tools(self):
        from mcp import Client
        from mcp.client.streamable_http import streamable_http_client
        import httpx2

        flow = self.flow("assistant", name="MCP calculator", visibility="public")
        token = self.admin.post("/api/auth/tokens", json={"audience": ["mcp"], "name": "test"}).json()["token"]

        async def call():
            async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=60) as http, \
                    Client(streamable_http_client(self.app.url + "/mcp", http_client=http)) as client:
                names = {tool.name for tool in (await client.list_tools()).tools}
                listed = await client.call_tool("list_flows", {})
                ran = await client.call_tool("run_flow", {"flow": flow["id"], "input": "What is 6 * 7?"})
                return names, listed, ran

        names, listed, ran = asyncio.run(call())
        self.assertTrue({"list_flows", "run_flow", "get_run", "rate_run", "describe_flow"} <= names)
        self.assertIn("MCP calculator", listed.content[0].text)
        result = json.loads(ran.content[0].text)
        self.assertEqual(result["status"], "done")
        self.assertEqual(result["steps"][0]["tools_used"], ["calculator"])
        unauthenticated = httpx.post(self.app.url + "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        self.assertEqual(unauthenticated.status_code, 401)
        self.assertIn("resource_metadata", unauthenticated.headers["www-authenticate"])

        server = self.admin.post("/api/mcp-servers", json={"name": "Self", "url": self.app.url + "/mcp", "headers": {"Authorization": f"Bearer {token}"}}).json()
        self.assertEqual(server["header_names"], ["Authorization"])
        self.assertNotIn(token, json.dumps(self.admin.get("/api/mcp-servers").json()))
        tested = self.admin.post(f"/api/mcp-servers/{server['id']}/test").json()
        self.assertTrue(tested["ok"], tested)
        spec = {"goal": "List flows", "nodes": [{"id": "input", "type": "input"}, {"id": "output", "type": "output"},
                {"id": "a", "type": "agent", "data": {"name": "Lister", "tools": [f"mcp:{server['id']}/list_flows"]}}],
                "edges": [{"source": "input", "target": "a"}, {"source": "a", "target": "output"}]}
        lister = self.admin.post("/api/flows", json={"name": "Lister", "spec": spec}).json()
        run = self.run_flow(lister["id"], "Which flows are there?")
        self.assertEqual(run["status"], "done", run["error"])
        self.assertEqual(run["steps"][0]["tool_calls"][0]["source"], "mcp")
        self.assertIn("MCP calculator", run["steps"][0]["tool_calls"][0]["result"])

    def test_versions_track_changes_and_restore(self):
        flow = self.flow("pipeline", name="Versioned")
        spec = flow["spec"]
        for node in spec["nodes"]:
            node["position"]["x"] += 40
        moved = self.admin.put(f"/api/flows/{flow['id']}", json={"spec": spec}).json()
        self.assertEqual(moved["version"], 1, "moving nodes is not a new version")
        writer = next(node for node in spec["nodes"] if node["data"].get("name") == "Writer")
        writer["data"]["instructions"] = "Write in plain English for a ten year old."
        original_tools = list(writer["data"]["tools"])
        writer["data"]["tools"] = original_tools + ["calculator"]
        changed = self.admin.put(f"/api/flows/{flow['id']}", json={"spec": spec, "note": "Simpler writing"}).json()
        self.assertEqual(changed["version"], 2)
        run = self.run_flow(flow["id"], "Write about tides")
        self.assertEqual(run["flow_version"], 2)

        listing = self.admin.get(f"/api/flows/{flow['id']}/versions").json()
        self.assertEqual([item["version"] for item in listing["versions"]], [2, 1])
        latest = listing["versions"][0]
        self.assertEqual((latest["note"], latest["author"], latest["stats"]["runs"]), ("Simpler writing", "boss", 1))
        self.assertIn("Writer: changed instructions.", latest["changes"])
        self.assertIn("Writer: added tool calculator.", latest["changes"])
        self.assertTrue(listing["versions"][1]["changes"][0].startswith("Created with 3 agents"))
        self.assertEqual(self.admin.get(f"/api/flows/{flow['id']}/versions/1").json()["spec"]["nodes"][0]["position"]["x"], spec["nodes"][0]["position"]["x"])

        restored = self.admin.post(f"/api/flows/{flow['id']}/versions/1/restore", json={}).json()
        self.assertEqual(restored["version"], 3)
        writer_now = next(node for node in restored["spec"]["nodes"] if node["data"].get("name") == "Writer")
        self.assertEqual(writer_now["data"]["tools"], original_tools)
        third = self.admin.get(f"/api/flows/{flow['id']}/versions/3").json()
        self.assertEqual((third["restored_from"], third["note"]), (1, "Restored version 1."))
        again = self.admin.post(f"/api/flows/{flow['id']}/versions/3/restore", json={})
        self.assertEqual(again.status_code, 400)
        compared = self.admin.get(f"/api/flows/{flow['id']}/versions/compare", params={"older": 2, "newer": 3}).json()
        self.assertIn("Writer: removed tool calculator.", compared["changes"])
        other = login(self.app.url, "chris")
        self.assertEqual(other.get(f"/api/flows/{flow['id']}/versions").status_code, 404)
        other.close()

    def test_export_and_import_between_instances(self):
        server = self.admin.post("/api/mcp-servers", json={"name": "Weather", "url": "https://weather.example.com/mcp",
                                                           "headers": {"Authorization": "Bearer weather-secret"}}).json()
        helper = self.flow("assistant", name="Exported helper", goal="Help the exported flow, and only it.")
        spec = {"goal": "Answer with help", "nodes": [{"id": "input", "type": "input"}, {"id": "output", "type": "output"},
                {"id": "a", "type": "agent", "data": {"name": "Lead", "tools": [f"flow:{helper['id']}", f"mcp:{server['id']}/forecast", "calculator"]}}],
                "edges": [{"source": "input", "target": "a"}, {"source": "a", "target": "output"}]}
        main = self.admin.post("/api/flows", json={"name": "Exported main", "spec": spec}).json()
        spec["nodes"][2]["data"]["instructions"] = "Be brief."
        self.admin.put(f"/api/flows/{main['id']}", json={"spec": spec, "note": "Brevity"})

        reply = self.admin.get(f"/api/flows/{main['id']}/export", params={"history": "true"})
        self.assertIn("attachment", reply.headers["content-disposition"])
        document = reply.json()
        self.assertEqual((document["format"], document["format_version"]), ("agentflow.flow", 1))
        self.assertEqual([item["version"] for item in document["history"]], [1, 2])
        self.assertEqual([item["name"] for item in document["dependencies"]["flows"]], ["Exported helper"])
        self.assertEqual(document["dependencies"]["mcp_servers"][0]["header_names"], ["Authorization"])
        self.assertNotIn("weather-secret", json.dumps(document))

        # Another instance: neither the flows nor the MCP server exist there.
        for item in (main, helper):
            self.admin.delete(f"/api/flows/{item['id']}")
        self.admin.delete(f"/api/mcp-servers/{server['id']}")
        preview = self.admin.post("/api/flows/import/preview", json={"document": document}).json()
        self.assertEqual((preview["name"], preview["history"], preview["mcp_servers"][0]["match"]), ("Exported main", 2, None))
        refused = self.admin.post("/api/flows/import", json={"document": document})
        self.assertEqual(refused.status_code, 400)
        self.assertIn("weather.example.com", refused.json()["detail"])

        imported = self.admin.post("/api/flows/import", json={"document": document, "missing_tools": "drop"}).json()
        flow = imported["flow"]
        self.assertEqual((flow["name"], flow["version"]), ("Exported main", 2))
        self.assertEqual([item["name"] for item in imported["created_subflows"]], ["Exported helper"])
        lead = flowspec.agent_nodes(flow["spec"])[0]["data"]
        self.assertEqual(lead["tools"], [f"flow:{imported['created_subflows'][0]['id']}", "calculator"])
        self.assertEqual(imported["dropped_tools"], [f"Lead: mcp:{server['id']}/forecast"])
        history = self.admin.get(f"/api/flows/{flow['id']}/versions").json()["versions"]
        self.assertIn("Brevity", history[0]["note"])
        self.assertIn("[v2 by boss", history[0]["note"])
        self.assertEqual(self.run_flow(flow["id"], "What is 2 + 2?")["status"], "done")

        weather = self.admin.post("/api/mcp-servers", json={"name": "Weather here", "url": "https://weather.example.com/mcp/"}).json()
        second = self.admin.post("/api/flows/import", json={"document": document, "history": False}).json()
        self.assertEqual(second["mcp_mapping"], {server["id"]: weather["id"]}, "matched by address")
        self.assertEqual([item["id"] for item in second["reused_subflows"]], [imported["created_subflows"][0]["id"]])
        self.assertEqual(second["flow"]["name"], "Exported main (2)")
        self.assertEqual(second["flow"]["version"], 1)
        self.assertIn(f"mcp:{weather['id']}/forecast", flowspec.agent_nodes(second["flow"]["spec"])[0]["data"]["tools"])
        bad = self.admin.post("/api/flows/import", json={"document": {"format": "something-else"}})
        self.assertEqual(bad.status_code, 400)


    def test_restart_marks_unfinished_runs_and_judgements(self):
        from backend import executor

        run = self.run_flow(self.flow("assistant")["id"], "What is 2 + 2?")
        with db.connection() as conn:
            conn.execute("UPDATE runs SET status = 'running', judgement = ? WHERE id = ?", (json.dumps({"pending": True}), run["id"]))
            conn.execute("UPDATE steps SET status = 'running', judgement = ? WHERE run_id = ?", (json.dumps({"pending": True}), run["id"]))
        self.assertGreaterEqual(executor.recover(), 1)
        reply = self.admin.get("/api/runs/batch", params={"ids": f"{run['id']},run_missing"}).json()
        self.assertEqual([item["id"] for item in reply["runs"]], [run["id"]])
        after = reply["runs"][0]
        self.assertEqual(after["status"], "failed")
        self.assertIn("Interrupted", after["error"])
        self.assertIn("Interrupted", after["judgement"]["error"])
        self.assertEqual(after["steps"][0]["status"], "cancelled")
        self.assertIn("Interrupted", after["steps"][0]["judgement"]["error"])
        make_user("chris", ["ux", "api", "mcp"])
        chris = login(self.app.url, "chris")
        try:
            self.assertEqual(chris.get("/api/runs/batch", params={"ids": run["id"]}).json()["runs"], [])
        finally:
            chris.close()

    def test_ui_is_compressed_and_assets_are_cached(self):
        page = self.admin.get("/")
        self.assertEqual(page.headers.get("cache-control"), "no-cache")
        script = next(part.split('"')[0] for part in page.text.split('src="')[1:] if "assets/" in part)
        asset = self.admin.get("/" + script.lstrip("./"), headers={"Accept-Encoding": "gzip"})
        self.assertEqual(asset.status_code, 200)
        self.assertEqual(asset.headers.get("content-encoding"), "gzip")
        self.assertIn("immutable", asset.headers.get("cache-control", ""))


if __name__ == "__main__":
    unittest.main()
