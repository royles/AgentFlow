"""The tool catalog: custom tools of four kinds, how they are explained and tried, and tool steps in a flow."""

import json
import os
import time
import unittest

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse

from backend import custom_tools, flowspec, versions
from backend.errors import BadRequest
from tests import fake_openai
from tests.helpers import Server, shared_app_server
from tests.test_agentflow import login, make_user

service = FastAPI()
seen: list[dict] = []


@service.get("/weather/{city}")
def weather(city: str, units: str = "c"):
    return {"city": city, "units": units, "temp_c": 20, "days": [{"outlook": "sunny"}, {"outlook": "rain"}]}


@service.post("/echo")
async def echo(request: Request):
    seen.append({"body": await request.json(), "headers": dict(request.headers)})
    return {"received": seen[-1]["body"], "token": request.headers.get("x-token")}


@service.get("/missing")
def missing():
    return JSONResponse({"error": "no such thing"}, status_code=404)


@service.get("/moved")
def moved():
    return RedirectResponse("http://example.com/")


def agent(node_id="writer", name="Writer"):
    return {"id": node_id, "type": "agent", "data": {"name": name, "role": "writes", "instructions": "Write the answer."}}


def chain(*steps, goal="Use a tool"):
    nodes = [{"id": "input", "type": "input"}, *steps, agent(), {"id": "output", "type": "output"}]
    ids = ["input", *[step["id"] for step in steps], "writer", "output"]
    return {"goal": goal, "nodes": nodes, "edges": [{"source": a, "target": b} for a, b in zip(ids, ids[1:])]}


def step(node_id, tool, arguments=None, name="Step", **data):
    return {"id": node_id, "type": "tool", "data": {"name": name, "tool": tool, "arguments": arguments or {}, **data}}


class ToolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = shared_app_server()
        cls.fake = Server(fake_openai.app).start()
        cls.web = Server(service).start()
        os.environ["AGENTFLOW_ALLOW_PRIVATE_URLS"] = "on"
        make_user("boss", ["admin", "ux", "api", "mcp"])
        make_user("maker", ["ux"])
        make_user("other", ["ux"])
        cls.admin = login(cls.app.url, "boss")
        cls.maker = login(cls.app.url, "maker")
        cls.other = login(cls.app.url, "other")
        models = {"openai": {"base_url": cls.fake.url + "/v1", "api_key": "sk-test"}, "llm": {"provider": "openai", "model": "fake-chat"}, "judge": {"provider": "same"}}
        assert cls.admin.put("/api/models", json=models).status_code == 200

    @classmethod
    def tearDownClass(cls):
        os.environ.pop("AGENTFLOW_ALLOW_PRIVATE_URLS", None)
        for client in (cls.admin, cls.maker, cls.other):
            client.close()
        cls.fake.stop()
        cls.web.stop()

    def tool(self, client=None, **fields) -> dict:
        n = time.time_ns()
        body = {"name": f"Tool {n}", "description": "Does a thing.", "kind": "template", "params": [{"name": "who", "type": "string"}], "config": {"text": "Hello {who}"}, **fields}
        reply = (client or self.admin).post("/api/tools/custom", json=body)
        self.assertEqual(reply.status_code, 201, reply.text)
        return reply.json()

    def http_tool(self, **config):
        return self.tool(
            name=f"Weather {time.time_ns()}", description="Current weather for a city.", kind="http",
            params=[{"name": "city", "type": "string", "description": "City name"}],
            config={"method": "GET", "url": f"{self.web.url}/weather/{{city}}", **config},
        )

    def refuses(self, text, **fields):
        reply = self.admin.post("/api/tools/custom", json={"name": f"Bad {time.time_ns()}", "description": "x", "kind": "template", "config": {"text": "hi"}, **fields})
        self.assertEqual(reply.status_code, 400, reply.text)
        self.assertIn(text, reply.json()["detail"])

    def try_tool(self, tool, arguments, client=None) -> dict:
        reply = (client or self.admin).post("/api/tools/custom/try", json={"id": tool["id"], "arguments": arguments})
        self.assertEqual(reply.status_code, 200, reply.text)
        return reply.json()

    def run_flow(self, spec, text="hello", seconds=20) -> dict:
        flow = self.admin.post("/api/flows", json={"name": f"Flow {time.time_ns()}", "spec": spec})
        self.assertEqual(flow.status_code, 201, flow.text)
        run = self.admin.post(f"/api/flows/{flow.json()['id']}/runs", json={"input": text}).json()
        deadline = time.time() + seconds
        while time.time() < deadline:
            run = self.admin.get(f"/api/runs/{run['id']}").json()
            if run["status"] in ("done", "failed", "waiting", "cancelled"):
                break
            time.sleep(0.1)
        return {"flow": flow.json(), "run": run}

    # --- making tools ------------------------------------------------------------------------

    def test_definitions_are_checked_with_a_reason_and_a_fix(self):
        self.refuses("no input called city", config={"text": "Weather in {city}"})
        self.refuses("used by AgentFlow itself", tool_name="calculator")
        self.refuses("used by AgentFlow itself", tool_name="ask_someone")
        self.refuses("Describe what the tool does", description="")
        self.refuses("Choose what the tool does", kind="script")
        self.refuses("Write the text", config={"text": ""})
        self.refuses("not the host name", kind="http", params=[{"name": "h", "type": "string"}], config={"url": "https://{h}.example.com/"})
        self.refuses("starting with https://", kind="http", config={"url": "ftp://example.com"})
        self.refuses("A GET request has no body", kind="http", config={"url": "https://example.com", "method": "GET", "body": "{}"})
        self.refuses("must be a number input", kind="formula", params=[{"name": "x", "type": "string"}], config={"expression": "{x} + 1"})
        self.refuses("formula is not valid", kind="formula", config={"expression": "__import__('os')"})
        self.refuses("Input name", params=[{"name": "Bad Name", "type": "string"}])
        self.refuses("Two inputs", params=[{"name": "a", "type": "string"}, {"name": "a", "type": "string"}])
        first = self.tool(tool_name=f"unique_{time.time_ns()}")
        self.refuses("already exists", tool_name=first["tool_name"])

    def test_template_formula_and_prompt_tools_run(self):
        template = self.tool()
        self.assertEqual(self.try_tool(template, {"who": "Ann"})["result"], "Hello Ann")
        missing = self.try_tool(template, {})
        self.assertFalse(missing["ok"])
        self.assertIn("missing the input 'who'", missing["result"])

        formula = self.tool(kind="formula", params=[{"name": "price", "type": "number"}, {"name": "qty", "type": "number"}], config={"expression": "{price} * {qty} * 1.2"})
        self.assertEqual(self.try_tool(formula, {"price": "10", "qty": 3})["result"], "36")
        wrong = self.try_tool(formula, {"price": "ten", "qty": 3})
        self.assertIn("must be a number", wrong["result"])

        prompt = self.tool(kind="prompt", params=[{"name": "text", "type": "string"}], config={"instructions": "Summarise: {text}", "temperature": 0.1})
        reply = self.try_tool(prompt, {"text": "a long note"})
        self.assertTrue(reply["ok"], reply)
        self.assertIn("a long note", reply["result"])

    def test_http_tool_fills_the_address_and_picks_a_value(self):
        whole = self.try_tool(self.http_tool(), {"city": "New York"})
        self.assertEqual(json.loads(whole["result"])["city"], "New York")
        picked = self.try_tool(self.http_tool(extract="days.1.outlook"), {"city": "Oslo"})
        self.assertEqual(picked["result"], "rain")
        missing = self.try_tool(self.http_tool(extract="nothing.here"), {"city": "Oslo"})
        self.assertIn("nothing at", missing["result"])
        query = self.try_tool(self.http_tool(query={"units": "{city}"}), {"city": "f"})
        self.assertEqual(json.loads(query["result"])["units"], "f")

    def test_http_tool_posts_a_typed_body_and_keeps_header_secrets(self):
        tool = self.tool(
            name=f"Echo {time.time_ns()}", kind="http", description="Sends a note.", headers={"X-Token": "s3cret-value"},
            params=[{"name": "text", "type": "string"}, {"name": "count", "type": "number"}, {"name": "urgent", "type": "boolean", "required": False}],
            config={"method": "POST", "url": f"{self.web.url}/echo", "body": json.dumps({"note": "{text}", "count": "{count}", "urgent": "{urgent}", "label": "n={count}"})},
        )
        result = self.try_tool(tool, {"text": "say \"hi\"", "count": "3", "urgent": "yes"})
        self.assertTrue(result["ok"], result)
        self.assertEqual(seen[-1]["body"], {"note": "say \"hi\"", "count": 3, "urgent": True, "label": "n=3"})
        self.assertEqual(seen[-1]["headers"]["x-token"], "s3cret-value")
        self.assertNotIn("s3cret-value", result["result"])
        self.assertIn("[hidden]", result["result"])
        stored = self.admin.get("/api/tool-catalog/detail", params={"ref": tool["ref"]}).json()
        self.assertNotIn("s3cret-value", json.dumps(stored))
        self.assertEqual(stored["definition"]["header_names"], ["X-Token"])
        self.assertIn("Can change data", " ".join(stored["steps"]))
        kept = self.admin.patch(f"/api/tools/custom/{tool['id']}", json={"description": "Sends a short note.", "headers": {"X-Token": ""}})
        self.assertEqual(kept.status_code, 200, kept.text)
        self.try_tool(tool, {"text": "again", "count": 1})
        self.assertEqual(seen[-1]["headers"]["x-token"], "s3cret-value")
        self.assertEqual(kept.json()["version"], 2)

    def test_http_tool_reports_failures_and_refuses_private_addresses(self):
        failed = self.try_tool(self.tool(kind="http", params=[], config={"url": f"{self.web.url}/missing"}), {})
        self.assertFalse(failed["ok"])
        self.assertIn("answered 404", failed["result"])
        moved = self.try_tool(self.tool(kind="http", params=[], config={"url": f"{self.web.url}/moved"}), {})
        self.assertIn("redirected", moved["result"])
        os.environ.pop("AGENTFLOW_ALLOW_PRIVATE_URLS")
        try:
            blocked = self.try_tool(self.http_tool(), {"city": "Oslo"})
        finally:
            os.environ["AGENTFLOW_ALLOW_PRIVATE_URLS"] = "on"
        self.assertFalse(blocked["ok"])
        self.assertIn("private network", blocked["result"])

    # --- the catalog -------------------------------------------------------------------------

    def test_the_catalog_lists_every_kind_and_explains_each(self):
        custom = self.http_tool(extract="city")
        listing = self.admin.get("/api/tool-catalog").json()["tools"]
        kinds = {item["kind"] for item in listing}
        self.assertTrue({"builtin", "custom", "flow"} <= kinds, kinds)
        found = next(item for item in listing if item["ref"] == custom["ref"])
        self.assertEqual(found["subtype"], "http")
        self.assertEqual(found["impact"], "external")
        self.assertIn("city", found["parameters"]["properties"])

        builtin = self.admin.get("/api/tool-catalog/detail", params={"ref": "calculator"}).json()
        self.assertIn("syntax tree", " ".join(builtin["steps"]))
        self.assertIn("def calculator", builtin["code"])
        self.assertTrue(builtin["can_try"])
        tried = self.admin.post("/api/tool-catalog/try", json={"ref": "calculator", "arguments": {"expression": "2 + 3 * 4"}}).json()
        self.assertEqual(tried["result"], "2 + 3 * 4 = 14")
        self.assertEqual(self.admin.post("/api/tool-catalog/try", json={"ref": "notes_write", "arguments": {}}).status_code, 400)

        detail = self.admin.get("/api/tool-catalog/detail", params={"ref": custom["ref"]}).json()
        text = " ".join(detail["steps"])
        self.assertIn("Sends a GET request", text)
        self.assertIn("city", text)
        self.assertEqual(detail["definition"]["config"]["extract"], "city")
        self.assertEqual(self.admin.get("/api/tool-catalog/detail", params={"ref": "custom:nope"}).status_code, 404)

    def test_a_draft_is_explained_and_tried_before_it_is_saved(self):
        draft = {"name": "Total", "description": "Add VAT.", "kind": "formula", "params": [{"name": "net", "type": "number"}], "config": {"expression": "{net} * 1.2"}}
        shown = self.admin.post("/api/tools/custom/preview", json=draft).json()
        self.assertEqual(shown["tool_name"], "total")
        self.assertIn("Puts the numbers into the formula", " ".join(shown["steps"]))
        ran = self.admin.post("/api/tools/custom/try", json={"definition": draft, "arguments": {"net": 100}}).json()
        self.assertEqual(ran["result"], "120")
        broken = self.admin.post("/api/tools/custom/preview", json={**draft, "config": {"expression": "{gross} * 1.2"}})
        self.assertEqual(broken.status_code, 400)
        self.assertEqual([item for item in self.admin.get("/api/tool-catalog").json()["tools"] if item["name"] == "total"], [])

    def test_ownership_and_sharing(self):
        mine = self.tool(self.maker, tool_name=f"mine_{time.time_ns()}")
        self.assertEqual(mine["visibility"], "private")
        self.assertEqual(self.other.get("/api/tool-catalog/detail", params={"ref": mine["ref"]}).status_code, 404)
        self.assertNotIn(mine["ref"], [item["ref"] for item in self.other.get("/api/tool-catalog").json()["tools"]])
        shared = self.maker.patch(f"/api/tools/custom/{mine['id']}", json={"visibility": "public"})
        self.assertEqual(shared.status_code, 200, shared.text)
        self.assertIn(mine["ref"], [item["ref"] for item in self.other.get("/api/tool-catalog").json()["tools"]])
        self.assertEqual(self.other.patch(f"/api/tools/custom/{mine['id']}", json={"description": "mine now"}).status_code, 403)
        self.assertEqual(self.other.delete(f"/api/tools/custom/{mine['id']}").status_code, 403)
        self.assertEqual(self.admin.patch(f"/api/tools/custom/{mine['id']}", json={"description": "Admin edit."}).status_code, 200)
        self.assertEqual(self.maker.delete(f"/api/tools/custom/{mine['id']}").status_code, 204)

    # --- agents and tool steps ---------------------------------------------------------------

    def test_an_agent_can_use_a_custom_tool(self):
        name = f"vat_{time.time_ns()}"
        formula = self.tool(kind="formula", tool_name=name, params=[{"name": "net", "type": "number"}], config={"expression": "{net} * 1.2"})
        spec = chain()
        spec["nodes"][1]["data"]["tools"] = [formula["ref"]]
        saved = self.run_flow(spec)
        self.assertEqual(saved["run"]["status"], "done", saved["run"].get("error"))
        offered = [call["body"]["tools"] for call in fake_openai.calls if any(item["function"]["name"] == name for item in call["body"].get("tools") or [])]
        self.assertTrue(offered)
        described = next(item["function"] for item in offered[0] if item["function"]["name"] == name)
        self.assertEqual(described["parameters"]["required"], ["net"])
        self.assertEqual(described["parameters"]["properties"]["net"]["type"], "number")

    def test_a_tool_step_runs_a_tool_and_passes_json_fields_on(self):
        weather = self.http_tool()
        convert = self.tool(kind="formula", tool_name=f"to_f_{time.time_ns()}", params=[{"name": "celsius", "type": "number"}], config={"expression": "{celsius} * 9 / 5 + 32"})
        spec = chain(step("fetch", weather.get("ref"), {"city": "{{input}}"}, name="Get weather"), step("convert", convert["ref"], {"celsius": "{{input.temp_c}}"}, name="To Fahrenheit"))
        result = self.run_flow(spec, "Paris")
        self.assertEqual(result["run"]["status"], "done", result["run"].get("error"))
        steps = {item["name"]: item for item in result["run"]["steps"]}
        self.assertEqual(json.loads(steps["Get weather"]["output"])["city"], "Paris")
        self.assertEqual(steps["To Fahrenheit"]["output"], "68")
        self.assertEqual(steps["To Fahrenheit"]["kind"], "tool")
        self.assertEqual(steps["To Fahrenheit"]["tool_calls"][0]["arguments"], {"celsius": 20})
        self.assertIn("68", steps["Writer"]["input"])

    def test_a_tool_step_with_one_input_takes_the_previous_output(self):
        result = self.run_flow(chain(step("calc", "calculator", name="Work it out")), "2 + 3 * 4")
        self.assertEqual(result["run"]["status"], "done", result["run"].get("error"))
        calc = next(item for item in result["run"]["steps"] if item["name"] == "Work it out")
        self.assertEqual(calc["output"], "2 + 3 * 4 = 14")

    def test_a_failing_tool_step_fails_the_run_and_says_why(self):
        result = self.run_flow(chain(step("fetch", self.http_tool(extract="nothing")["ref"], {"city": "{{input}}"}, name="Get weather")), "Paris")
        self.assertEqual(result["run"]["status"], "failed")
        self.assertIn("Get weather could not run", result["run"]["error"])
        self.assertIn("nothing at", result["run"]["error"])
        failed = next(item for item in result["run"]["steps"] if item["name"] == "Get weather")
        self.assertEqual(failed["status"], "failed")
        bad_path = self.run_flow(chain(step("calc", "calculator", {"expression": "{{input.x}}"}, name="Pick")), "not json")
        self.assertEqual(bad_path["run"]["status"], "failed")
        self.assertIn("to be JSON", bad_path["run"]["error"])

    def test_a_tool_step_can_ask_first(self):
        saved = self.run_flow(chain(step("calc", "calculator", name="Work it out", ask_first=True)), "6 * 7")
        self.assertEqual(saved["run"]["status"], "waiting")
        [ask] = saved["run"]["pending_approvals"]
        self.assertEqual(ask["tool"]["ref"], "calculator")
        self.assertEqual(self.admin.post(f"/api/approvals/{ask['id']}/decision", json={"decision": "accept"}).status_code, 200)
        deadline = time.time() + 20
        while time.time() < deadline:
            run = self.admin.get(f"/api/runs/{saved['run']['id']}").json()
            if run["status"] in ("done", "failed"):
                break
            time.sleep(0.1)
        self.assertEqual(run["status"], "done", run.get("error"))
        calc = next(item for item in run["steps"] if item["name"] == "Work it out")
        self.assertEqual(calc["output"], "6 * 7 = 42")

        second = self.run_flow(chain(step("calc", "calculator", name="Work it out", ask_first=True)), "6 * 7")
        [ask] = second["run"]["pending_approvals"]
        self.admin.post(f"/api/approvals/{ask['id']}/decision", json={"decision": "reject", "note": "not now"})
        deadline = time.time() + 20
        while time.time() < deadline:
            run = self.admin.get(f"/api/runs/{second['run']['id']}").json()
            if run["status"] not in ("running", "waiting", "queued"):
                break
            time.sleep(0.1)
        self.assertEqual(run["outcome"], "partial", run)
        self.assertIn("rejected: not now", run["output"])

    # --- the spec and the history ------------------------------------------------------------

    def test_tool_steps_are_checked(self):
        def bad(node, text):
            with self.assertRaises(BadRequest) as caught:
                flowspec.normalise(chain(node))
            self.assertIn(text, str(caught.exception))

        bad(step("a", "", name="Pick"), "choose the tool")
        bad(step("a", "nonsense", name="Pick"), "unknown tool")
        bad(step("a", "mcp:srv", name="Pick"), "one tool from the MCP server")
        clean = flowspec.normalise(chain(step("a", "calculator", {"expression": "1+1", "": "x"}, name="Pick")))
        self.assertEqual(clean["nodes"][1]["data"], {"name": "Pick", "tool": "calculator", "arguments": {"expression": "1+1"}, "ask_first": False})
        self.assertEqual(flowspec.tool_refs(clean), {"calculator"})
        loose = chain(step("a", "calculator", name="Pick"))
        loose["edges"] = [edge for edge in loose["edges"] if edge["target"] != "a"]
        with self.assertRaises(BadRequest):
            flowspec.normalise(loose)

    def test_a_flow_cannot_use_a_tool_that_is_missing(self):
        reply = self.admin.post("/api/flows", json={"name": "Missing", "spec": chain(step("a", "custom:gone", name="Pick"))})
        self.assertEqual(reply.status_code, 404, reply.text)

    def test_history_says_what_changed_in_a_tool_step(self):
        old = flowspec.normalise(chain(step("a", "calculator", {"expression": "1"}, name="Pick")))
        new = flowspec.normalise(chain(step("a", "calculator", {"expression": "2"}, name="Pick", ask_first=True)))
        changes = versions.diff(old, "Use a tool", new, "Use a tool")
        self.assertIn("Pick: changed its arguments.", changes)
        self.assertIn("Pick: now asks first.", changes)

    def test_a_tool_in_use_cannot_be_deleted(self):
        tool = self.tool(tool_name=f"used_{time.time_ns()}")
        saved = self.run_flow(chain(step("a", tool["ref"], {"who": "x"}, name="Greet")))
        reply = self.admin.delete(f"/api/tools/custom/{tool['id']}")
        self.assertEqual(reply.status_code, 400)
        self.assertIn("is used by", reply.json()["detail"])
        listing = self.admin.get("/api/tool-catalog").json()["tools"]
        self.assertEqual(next(item for item in listing if item["ref"] == tool["ref"])["used_by"], 1)
        self.assertEqual(self.admin.delete(f"/api/flows/{saved['flow']['id']}").status_code, 204)
        self.assertEqual(self.admin.delete(f"/api/tools/custom/{tool['id']}").status_code, 204)

    # --- moving flows ------------------------------------------------------------------------

    def test_export_carries_custom_tools_and_import_reuses_or_makes_them(self):
        tool = self.tool(kind="http", tool_name=f"carry_{time.time_ns()}", headers={"X-Token": "never-exported"}, params=[{"name": "city", "type": "string"}],
                         config={"url": f"{self.web.url}/weather/{{city}}"})
        flow = self.admin.post("/api/flows", json={"name": f"Carry {time.time_ns()}", "spec": chain(step("a", tool["ref"], {"city": "{{input}}"}, name="Get it"))}).json()
        document = self.admin.get(f"/api/flows/{flow['id']}/export").json()
        self.assertNotIn("never-exported", json.dumps(document))
        [carried] = document["dependencies"]["custom_tools"]
        self.assertEqual(carried["header_names"], ["X-Token"])
        self.assertEqual(carried["config"]["url"], f"{self.web.url}/weather/{{city}}")

        same = self.admin.post("/api/flows/import", json={"document": document, "history": False}).json()
        self.assertEqual(same["created_tools"], [])
        self.assertEqual(same["flow"]["spec"]["nodes"][1]["data"]["tool"], tool["ref"])

        document["dependencies"]["custom_tools"][0]["config"]["extract"] = "city"
        changed = self.admin.post("/api/flows/import", json={"document": document, "history": False}).json()
        [made] = changed["created_tools"]
        self.assertNotEqual(made["id"], tool["id"])
        self.assertEqual(changed["flow"]["spec"]["nodes"][1]["data"]["tool"], f"custom:{made['id']}")
        self.assertTrue(any("header values" in note for note in changed["notes"]))
        new = self.admin.get(f"/api/tool-catalog/detail", params={"ref": f"custom:{made['id']}"}).json()
        self.assertTrue(new["name"].startswith(tool["tool_name"][:36]))
        self.assertNotEqual(new["name"], tool["tool_name"])

    def test_definitions_survive_coercion_edge_cases(self):
        params = [{"name": "n", "type": "number", "required": False, "default": "5"}, {"name": "flag", "type": "boolean", "required": False}]
        values = custom_tools.coerce(params, {})
        self.assertEqual(values, {"n": 5, "flag": False})
        self.assertEqual(custom_tools.coerce(params, {"n": 2.5, "flag": "no"}), {"n": 2.5, "flag": False})
        with self.assertRaises(Exception):
            custom_tools.coerce(params, {"flag": "maybe"})


if __name__ == "__main__":
    unittest.main()
