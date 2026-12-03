"""The STDIO proxy starts from a fresh install and serves the gateway's tools.

The fake gateway from conftest stands in for mcp.calendesk.com. The proxy runs as
a separate process, the way MCP clients start it.
"""

import json
import os
import subprocess
import sys

import pytest
from conftest import FakeGateway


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
        # Closing stdin is how an MCP client ends a STDIO server; a clean exit also lets coverage save.
        self.proc.stdin.close()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
            pytest.fail("proxy did not exit after its stdin closed")


@pytest.fixture
def proxy(gateway_url):
    proxy = Proxy(gateway_url)
    init = proxy.request("initialize", {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    })
    assert init["result"]["serverInfo"]["name"] == "calendesk"
    proxy.notify("notifications/initialized")
    yield proxy
    proxy.close()


def forwarded_calls():
    return [
        (r["body"]["params"], r["headers"].get("X-Api-Key"), r["headers"].get("X-Tenant"))
        for r in FakeGateway.requests
        if r["body"].get("method") == "tools/call"
    ]


def test_proxy_starts_and_lists_gateway_tools(proxy):
    tools = proxy.request("tools/list", {})["result"]["tools"]

    assert [t["name"] for t in tools] == ["create_booking", "list_services", "get_account"]
    last = FakeGateway.requests[-1]
    assert {"method": "tools/list"}.items() <= last["body"].items()
    assert (last["headers"].get("X-Api-Key"), last["headers"].get("X-Tenant")) == ("test-key", "test-tenant")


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
