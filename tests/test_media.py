"""Images an MCP tool returns are kept with the run and shown inline, not dropped as "[image]"."""

import base64
import os
import tempfile
import unittest

os.environ.setdefault("AGENTFLOW_DATA_DIR", tempfile.mkdtemp(prefix="agentflow-media-test-"))

from mcp.server.mcpserver import Image, MCPServer

from backend import db, mcp_servers, media
from backend.errors import NotFound
from tests.helpers import Server

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGP4z8DwHwAFAAH/q842iQAAAABJRU5ErkJggg==")


def chart_server() -> Server:
    mcp = MCPServer("charts")

    @mcp.tool()
    def draw() -> list:
        """Draw a chart."""
        return [Image(data=PNG, format="png"), "spec: {}"]

    return Server(mcp.streamable_http_app(stateless_http=True, json_response=True)).start()


class ImageResultTests(unittest.TestCase):
    def test_an_image_result_is_carried_with_the_text(self):
        server = chart_server()
        self.addCleanup(server.stop)
        row = mcp_servers.create({"name": "Charts", "url": server.url + "/mcp"})
        self.addCleanup(mcp_servers.delete, row["id"])
        result = mcp_servers.call_tool(row["id"], "draw", {})
        self.assertEqual(str(result), "spec: {}")
        self.assertEqual([(mime, data) for mime, data in result.media], [("image/png", PNG)])

    def test_files_are_kept_per_run_and_limited(self):
        with db.connection() as conn:
            conn.execute("INSERT INTO runs (id, flow_id, flow_name, flow_version, spec, input, status, created_at) VALUES ('run_x', 'f', 'F', 1, '{}', 'hi', 'done', 1)")
        kept = media.save("run_x", "step_x", [("image/png", PNG)] * (media.MAX_PER_RUN + 5))
        self.assertEqual(len(kept), media.MAX_PER_RUN)

    def test_unknown_media_is_not_found(self):
        with self.assertRaises(NotFound):
            media.get("img_missing")


if __name__ == "__main__":
    unittest.main()
