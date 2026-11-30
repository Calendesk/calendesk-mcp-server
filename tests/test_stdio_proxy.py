"""The STDIO proxy starts from a fresh install and serves the gateway's tools.

A local fake gateway stands in for mcp.calendesk.com, so the tests never leave
the machine. The proxy runs as a separate process, the way MCP clients start it.
"""

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

TOOLS = [
    {
        "name": "create_booking",
        "description": "Create a booking",
        "inputSchema": {
            "type": "object",
            "properties": {"service_id": {"type": "integer"}, "note": {"type": "string"}},
            "required": ["service_id"],
        },
    },
    {
        "name": "list_services",
        "description": "List services",
        "inputSchema": {
            "type": "object",
            "properties": {"limit": {"type": "integer"}, "search": {"type": "string"}},
        },
    },
    {
        "name": "get_account",
        "description": "Show the account",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


class FakeGateway(BaseHTTPRequestHandler):
    requests = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeGateway.requests.append((body, self.headers.get("X-Api-Key"), self.headers.get("X-Tenant")))
        method = body.get("method")
        if method == "initialize":
            result = {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}}, "serverInfo": {"name": "fake", "version": "1"}}
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call":
            result = {"content": [{"type": "text", "text": "ran " + body["params"]["name"]}]}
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


class Proxy:
    def __init__(self, gateway_url):
        env = {
            **os.environ,
            "CALENDESK_GATEWAY_URL": gateway_url,
            "CALENDESK_API_KEY": "test-key",
            "CALENDESK_TENANT": "test-tenant",
        }
        self.proc = subprocess.Popen(
            [sys.executable, "-c", "from calendesk_mcp.server import main; main()"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        self.next_id = 0

    def request(self, method, params):
        self.next_id += 1
        self._send({"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params})
        line = self.proc.stdout.readline()
        if not line:
            pytest.fail("proxy exited:\n" + self.proc.stderr.read())
        return json.loads(line)

    def notify(self, method):
        self._send({"jsonrpc": "2.0", "method": method})

    def _send(self, message):
        self.proc.stdin.write(json.dumps(message) + "\n")
        self.proc.stdin.flush()

    def call(self, name, arguments):
        return self.request("tools/call", {"name": name, "arguments": arguments})["result"]

    def close(self):
        self.proc.kill()
        self.proc.wait()


@pytest.fixture
def proxy():
    FakeGateway.requests = []
    server = HTTPServer(("127.0.0.1", 0), FakeGateway)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    proxy = Proxy(f"http://127.0.0.1:{server.server_port}")
    init = proxy.request("initialize", {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    })
    assert init["result"]["serverInfo"]["name"] == "calendesk"
    proxy.notify("notifications/initialized")
    yield proxy
    proxy.close()
    server.shutdown()


def forwarded_calls():
    return [(body["params"], key, tenant) for body, key, tenant in FakeGateway.requests if body.get("method") == "tools/call"]


def test_proxy_starts_and_lists_gateway_tools(proxy):
    tools = proxy.request("tools/list", {})["result"]["tools"]

    assert [t["name"] for t in tools] == ["create_booking", "list_services", "get_account"]
    assert ({"method": "tools/list"}.items() <= FakeGateway.requests[-1][0].items())
    assert FakeGateway.requests[-1][1:] == ("test-key", "test-tenant")


def test_required_argument_is_forwarded_and_omitted_optional_is_not(proxy):
    result = proxy.call("create_booking", {"service_id": 7})

    assert result.get("isError") is not True, result
    assert result["content"][0]["text"] == "ran create_booking"
    assert forwarded_calls() == [({"name": "create_booking", "arguments": {"service_id": 7}}, "test-key", "test-tenant")]


def test_optional_arguments_are_forwarded_only_when_passed(proxy):
    proxy.call("list_services", {})
    proxy.call("list_services", {"search": "yoga"})
    proxy.call("list_services", {"limit": 5, "search": "yoga"})

    assert [params["arguments"] for params, _, _ in forwarded_calls()] == [
        {},
        {"search": "yoga"},
        {"limit": 5, "search": "yoga"},
    ]


def test_tool_without_parameters_is_called_with_no_arguments(proxy):
    result = proxy.call("get_account", {})

    assert result.get("isError") is not True, result
    assert forwarded_calls() == [({"name": "get_account", "arguments": {}}, "test-key", "test-tenant")]


def test_missing_required_argument_is_refused_without_a_gateway_call(proxy):
    result = proxy.call("create_booking", {"note": "first visit"})

    assert result["isError"] is True
    assert forwarded_calls() == []
