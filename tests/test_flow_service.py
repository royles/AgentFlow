"""The flow-service manifest matches this app's real MCP tools and routes, and announcing reaches a hub."""

import asyncio
import json
import os
import re
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

os.environ.setdefault("AGENTFLOW_DATA_DIR", tempfile.mkdtemp(prefix="agentflow-manifest-"))

from fastapi.testclient import TestClient

from backend import flow_service
from backend.main import app
from backend.mcp_server import mcp


def _routes(manifest: dict) -> list[str]:
    found = []
    for item in manifest["consumes"]:
        found.extend((item.get("configure") or {}).values())
    found.extend(value for key, value in manifest["tokens"].items() if key != "audiences")
    found.extend(item["list"] for item in manifest["resources"])
    found.extend(value for key, value in (manifest.get("flows") or {}).items() if key != "tool_ref")
    return found


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.manifest = TestClient(app).get("/.well-known/flow-service.json").json()

    def test_ui_links_are_paths_on_this_app(self):
        ui = self.manifest["ui"]
        links = [value for key, value in ui.items() if key != "resources"] + list(ui["resources"].values())
        self.assertTrue(links)
        for link in links:
            self.assertTrue(link.startswith("/") and not link.startswith("//"), link)
        kinds = {item["kind"] for item in self.manifest["resources"]}
        self.assertTrue(set(ui["resources"]) <= kinds)

    def test_it_is_public_and_describes_this_app(self):
        reply = TestClient(app).get("/.well-known/flow-service.json")
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(self.manifest["spec"], "flow-service/1")
        self.assertEqual(self.manifest["kind"], "agentflow")
        self.assertIsInstance(self.manifest["auth"], bool)

    def test_every_tool_it_lists_exists(self):
        names = {tool.name for tool in asyncio.run(mcp.list_tools())}
        for item in self.manifest["provides"]:
            self.assertTrue(set(item["tools"]) <= names, f"{item['capability']}: {set(item['tools']) - names}")

    def test_every_route_it_lists_exists(self):
        def walk(routes):
            for route in routes:
                included = getattr(route, "original_router", None)
                yield from walk(included.routes) if included is not None else [route]

        known = set()
        for route in walk(app.routes):
            for method in getattr(route, "methods", None) or []:
                known.add((method, re.sub(r"\{[^}]+\}", "{}", route.path)))
        for spec in _routes(self.manifest):
            method, _, path = spec.partition(" ")
            self.assertIn((method, re.sub(r"\{[^}]+\}", "{}", path)), known, spec)


class PeerTests(unittest.TestCase):
    def test_peers_are_kept_and_cleaned(self):
        record = flow_service.set_peers({"registry": {"name": "IntelligentFlow", "url": "https://hub.example.com"}, "peers": [
            {"name": "ChartFlow", "kind": "chartflow", "url": "https://chartflow.example.com", "mcp_url": "https://chartflow.example.com/mcp",
             "provides": ["chart.render", 7], "token": "never kept"},
            {"name": "No URL", "url": "javascript:alert(1)"},
            "junk",
        ]})
        self.assertEqual([peer["name"] for peer in record["peers"]], ["ChartFlow"])
        self.assertEqual(record["peers"][0]["provides"], ["chart.render"])
        self.assertNotIn("token", record["peers"][0])
        self.assertEqual(flow_service.peers()["peers"], record["peers"])
        self.assertEqual(flow_service.peers()["registry"]["name"], "IntelligentFlow")
        flow_service.set_peers({"registry": None, "peers": []})
        self.assertEqual(flow_service.peers()["peers"], [])

    def test_a_malformed_list_is_refused(self):
        with self.assertRaises(flow_service.BadRequest):
            flow_service.set_peers({"peers": "nope"})

    def test_agents_can_read_peers_over_mcp(self):
        names = {tool.name for tool in asyncio.run(mcp.list_tools())}
        self.assertIn("list_peers", names)

    def test_only_admins_may_replace_peers(self):
        from backend.security import config

        self.assertTrue(any("PUT" in methods and pattern.match("/api/peers") for methods, pattern in config.ADMIN_ROUTES))


class AnnounceTests(unittest.TestCase):
    def test_nothing_is_sent_without_hub_settings(self):
        with mock.patch.dict(os.environ, {"AGENTFLOW_HUB_URL": "", "AGENTFLOW_HUB_KEY": "", "AGENTFLOW_PUBLIC_URL": ""}), \
                mock.patch.object(flow_service.threading, "Thread") as thread:
            flow_service.announce()
        thread.assert_not_called()

    def test_it_posts_its_public_url_with_the_key(self):
        received = {}
        done = threading.Event()

        class Hub(BaseHTTPRequestHandler):
            def do_POST(self):
                received["path"] = self.path
                received["key"] = self.headers.get("X-Announce-Key")
                received["body"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"{}")
                done.set()

            def log_message(self, *args):
                pass

        hub = HTTPServer(("127.0.0.1", 0), Hub)
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        try:
            settings = {"AGENTFLOW_HUB_URL": f"http://127.0.0.1:{hub.server_port}/", "AGENTFLOW_HUB_KEY": "secret",
                        "AGENTFLOW_PUBLIC_URL": "https://agentflow.example.com/"}
            with mock.patch.dict(os.environ, settings):
                flow_service.announce()
            self.assertTrue(done.wait(10))
        finally:
            hub.shutdown()
        self.assertEqual(received["path"], "/api/announce")
        self.assertEqual(received["key"], "secret")
        self.assertEqual(received["body"]["url"], "https://agentflow.example.com")


if __name__ == "__main__":
    unittest.main()
