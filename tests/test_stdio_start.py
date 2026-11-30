"""The STDIO proxy starts from a fresh install and lists the gateway's tools.

A local fake gateway stands in for mcp.calendesk.com, so the test never leaves
the machine. The proxy runs as a separate process, the way MCP clients start it.
"""

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

TOOL = {
    "name": "list_services",
    "description": "List services",
    "inputSchema": {"type": "object", "properties": {"limit": {"type": "integer"}}},
}


class FakeGateway(BaseHTTPRequestHandler):
    calls = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeGateway.calls.append((body.get("method"), self.headers.get("X-Api-Key"), self.headers.get("X-Tenant")))
        if body.get("method") == "initialize":
            result = {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}}, "serverInfo": {"name": "fake", "version": "1"}}
        elif body.get("method") == "tools/list":
            result = {"tools": [TOOL]}
        else:
            self.send_response(202)
            self.end_headers()
            return
        payload = json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": result}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("mcp-session-id", "session-1")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


@pytest.fixture
def gateway():
    FakeGateway.calls = []
    server = HTTPServer(("127.0.0.1", 0), FakeGateway)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def rpc(proc, message):
    proc.stdin.write(json.dumps(message) + "\n")
    proc.stdin.flush()
    if "id" not in message:
        return None
    line = proc.stdout.readline()
    if not line:
        pytest.fail("proxy exited:\n" + proc.stderr.read())
    return json.loads(line)


def test_proxy_starts_and_lists_gateway_tools(gateway):
    env = {
        **os.environ,
        "CALENDESK_GATEWAY_URL": gateway,
        "CALENDESK_API_KEY": "test-key",
        "CALENDESK_TENANT": "test-tenant",
    }
    proc = subprocess.Popen(
        [sys.executable, "-c", "from calendesk_mcp.server import main; main()"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    try:
        init = rpc(proc, {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}},
        })
        assert init["result"]["serverInfo"]["name"] == "calendesk"
        rpc(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})

        tools = rpc(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        assert [t["name"] for t in tools["result"]["tools"]] == ["list_services"]
    finally:
        proc.kill()
        proc.wait()

    assert ("tools/list", "test-key", "test-tenant") in FakeGateway.calls
