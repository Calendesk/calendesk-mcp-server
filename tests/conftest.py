"""A local fake gateway that stands in for mcp.calendesk.com, so no test leaves the machine."""

import json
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
    """Answers the MCP calls the proxy makes; each test sets the class attributes it needs."""

    requests: list[dict] = []
    tools: list[dict] = TOOLS
    session_id: str | None = "session-1"
    status: dict[str, int] = {}
    call_result: dict | None = None
    raw_body: dict[str, bytes] = {}

    @classmethod
    def reset(cls):
        cls.requests = []
        cls.tools = TOOLS
        cls.session_id = "session-1"
        cls.status = {}
        cls.call_result = None
        cls.raw_body = {}

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeGateway.requests.append({"path": self.path, "body": body, "headers": dict(self.headers)})
        method = body.get("method")
        if method == "initialize":
            result = {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}}, "serverInfo": {"name": "fake", "version": "1"}}
        elif method == "tools/list":
            result = {"tools": FakeGateway.tools}
        elif method == "tools/call":
            result = FakeGateway.call_result or {"content": [{"type": "text", "text": "ran " + body["params"]["name"]}]}
        else:
            self.send_response(202)
            self.end_headers()
            return
        status = FakeGateway.status.get(method, 200)
        payload = FakeGateway.raw_body.get(method) or json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": result}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        if FakeGateway.session_id:
            self.send_header("mcp-session-id", FakeGateway.session_id)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


@pytest.fixture
def gateway_url():
    """The base URL of a fake gateway that runs for one test."""
    FakeGateway.reset()
    server = HTTPServer(("127.0.0.1", 0), FakeGateway)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()
