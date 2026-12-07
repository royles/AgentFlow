"""Testing an MCP server that never answers gives up in bounded time and says what to check."""

import os
import socket
import tempfile
import threading
import time
import unittest
from unittest import mock

os.environ.setdefault("AGENTFLOW_DATA_DIR", tempfile.mkdtemp(prefix="agentflow-mcp-test-"))

from backend import mcp_servers


class SilentServer:
    """Accepts connections and reads requests, but never replies."""

    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen()
        self.url = f"http://127.0.0.1:{self.sock.getsockname()[1]}/mcp"
        self.held = []
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            self.held.append(conn)

    def close(self):
        self.sock.close()
        for conn in self.held:
            conn.close()


class McpServerTestTimeouts(unittest.TestCase):
    def test_a_silent_server_fails_quickly_with_a_clear_reason(self):
        silent = SilentServer()
        self.addCleanup(silent.close)
        server = mcp_servers.create({"name": "Silent", "url": silent.url})
        self.addCleanup(mcp_servers.delete, server["id"])
        started = time.monotonic()
        with mock.patch.object(mcp_servers, "TEST_TIMEOUT", 1):
            result = mcp_servers.test(server["id"])
        self.assertLess(time.monotonic() - started, 15)
        self.assertFalse(result["ok"])
        self.assertIn("did not answer within", result["detail"])
        self.assertIn(silent.url, result["detail"])

    def test_nothing_listening_says_it_could_not_be_reached(self):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        server = mcp_servers.create({"name": "Gone", "url": f"http://127.0.0.1:{port}/mcp"})
        self.addCleanup(mcp_servers.delete, server["id"])
        result = mcp_servers.test(server["id"])
        self.assertFalse(result["ok"])
        self.assertIn("could not be reached", result["detail"])
        self.assertIn("Seen from AgentFlow: 127.0.0.1 resolves to 127.0.0.1", result["detail"])
        self.assertIn("no TCP connection", result["diagnosis"])

    def test_the_diagnosis_names_a_proxy_that_requests_would_use(self):
        env = {"HTTPS_PROXY": "http://user:secret@proxy.example:3128", "NO_PROXY": ""}
        with mock.patch.dict(os.environ, env):
            found = mcp_servers.diagnose("https://docflow.example.invalid/mcp", wait=2)
        self.assertIn("go through the proxy http://proxy.example:3128", found)
        self.assertNotIn("secret", found)
        with mock.patch.dict(os.environ, {**env, "NO_PROXY": "docflow.example.invalid"}):
            self.assertNotIn("proxy", mcp_servers.diagnose("https://docflow.example.invalid/mcp", wait=2))


if __name__ == "__main__":
    unittest.main()
