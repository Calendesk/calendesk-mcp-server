"""The proxy module in-process: tool discovery at import, argument models, forwarding, start-up errors.

Importing calendesk_mcp.server discovers the gateway's tools, so each test imports a fresh copy
against the fake gateway from conftest.
"""

import asyncio
import importlib
import json
import sys

import pytest
from conftest import FakeGateway
from mcp.server.fastmcp.exceptions import ToolError

ALL_TYPES_TOOL = {
    "name": "all_types",
    "description": "Every parameter type",
    "inputSchema": {
        "type": "object",
        "properties": {
            "count": {"type": "integer"},
            "active": {"type": "boolean"},
            "price": {"type": "number"},
            "ids": {"type": "array"},
            "meta": {"type": "object"},
            "name": {"type": "string"},
            "untyped": {},
            "unknown": {"type": "uuid"},
        },
        "required": ["count", "active", "price", "ids", "meta", "name", "untyped", "unknown"],
    },
}


@pytest.fixture
def load_server(gateway_url, monkeypatch):
    """Import a fresh calendesk_mcp.server against the fake gateway; a developer's .env is never read."""
    monkeypatch.setattr("dotenv.load_dotenv", lambda *args, **kwargs: False)
    monkeypatch.setenv("CALENDESK_GATEWAY_URL", gateway_url)
    monkeypatch.setenv("CALENDESK_API_KEY", "test-key")
    monkeypatch.setenv("CALENDESK_TENANT", "test-tenant")

    def load():
        sys.modules.pop("calendesk_mcp.server", None)
        return importlib.import_module("calendesk_mcp.server")

    yield load
    sys.modules.pop("calendesk_mcp.server", None)


def gateway_calls(method):
    return [r for r in FakeGateway.requests if r["body"].get("method") == method]


def list_tools(server):
    return {t.name: t for t in asyncio.run(server.mcp.list_tools())}


def call(server, name, arguments):
    return asyncio.run(server.mcp.call_tool(name, arguments))


def test_import_opens_a_session_and_registers_every_gateway_tool(load_server, capsys):
    server = load_server()

    assert [r["body"]["method"] for r in FakeGateway.requests] == ["initialize", "notifications/initialized", "tools/list"]
    init = FakeGateway.requests[0]
    assert init["body"]["params"] == {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "calendesk-mcp-server", "version": "0.1.0"},
    }
    for r in FakeGateway.requests:
        assert (r["headers"]["X-Api-Key"], r["headers"]["X-Tenant"]) == ("test-key", "test-tenant")
        assert r["headers"]["Content-Type"] == "application/json"
        assert r["headers"]["Accept"] == "application/json"
    assert "mcp-session-id" not in init["headers"]
    assert FakeGateway.requests[1]["headers"]["mcp-session-id"] == "session-1"
    assert FakeGateway.requests[2]["headers"]["mcp-session-id"] == "session-1"

    tools = list_tools(server)
    assert list(tools) == ["create_booking", "list_services", "get_account"]
    assert tools["create_booking"].description == "Create a booking"
    assert "Registered 3 tools from Calendesk" in capsys.readouterr().err


def test_trailing_slash_of_the_gateway_url_is_dropped(load_server, gateway_url, monkeypatch):
    monkeypatch.setenv("CALENDESK_GATEWAY_URL", gateway_url + "/mcp/")

    load_server()

    assert {r["path"] for r in FakeGateway.requests} == {"/mcp"}


def test_gateway_without_a_session_id_gets_no_session_header(load_server):
    FakeGateway.session_id = None
    server = load_server()

    call(server, "get_account", {})

    assert all("mcp-session-id" not in r["headers"] for r in FakeGateway.requests)


def test_gateway_with_no_tools_registers_none(load_server, capsys):
    FakeGateway.tools = []

    server = load_server()

    assert list_tools(server) == {}
    assert "Registered 0 tools from Calendesk" in capsys.readouterr().err


def test_tool_without_description_or_schema_is_registered_with_no_arguments(load_server):
    FakeGateway.tools = [{"name": "ping"}]

    server = load_server()

    tool = list_tools(server)["ping"]
    assert tool.description == ""
    assert tool.inputSchema["properties"] == {}
    assert tool.inputSchema.get("required", []) == []


def test_gateway_types_become_argument_types_and_unknown_ones_become_strings(load_server):
    FakeGateway.tools = [ALL_TYPES_TOOL]

    server = load_server()

    schema = list_tools(server)["all_types"].inputSchema
    types = {name: spec.get("type") for name, spec in schema["properties"].items()}
    assert types == {
        "count": "integer",
        "active": "boolean",
        "price": "number",
        "ids": "array",
        "meta": "object",
        "name": "string",
        "untyped": "string",
        "unknown": "string",
    }
    assert schema["required"] == list(types)


def test_optional_parameters_default_to_none_and_required_ones_have_no_default(load_server):
    server = load_server()

    schema = list_tools(server)["create_booking"].inputSchema
    assert schema["required"] == ["service_id"]
    assert "default" not in schema["properties"]["service_id"]
    assert schema["properties"]["note"]["default"] is None
    assert {"type": "null"} in schema["properties"]["note"]["anyOf"]


def test_call_forwards_the_arguments_with_credentials_and_session(load_server):
    server = load_server()

    content, structured = call(server, "create_booking", {"service_id": 7, "note": "first visit"})

    [forwarded] = gateway_calls("tools/call")
    assert forwarded["body"] == {
        "jsonrpc": "2.0",
        "id": 3,
        "method": "tools/call",
        "params": {"name": "create_booking", "arguments": {"service_id": 7, "note": "first visit"}},
    }
    assert forwarded["headers"]["X-Api-Key"] == "test-key"
    assert forwarded["headers"]["X-Tenant"] == "test-tenant"
    assert forwarded["headers"]["mcp-session-id"] == "session-1"
    assert [c.text for c in content] == ["ran create_booking"]
    assert structured == {"result": "ran create_booking"}


def test_call_reads_credentials_at_call_time(load_server, monkeypatch):
    server = load_server()
    monkeypatch.setenv("CALENDESK_API_KEY", "rotated-key")

    call(server, "get_account", {})

    [forwarded] = gateway_calls("tools/call")
    assert forwarded["headers"]["X-Api-Key"] == "rotated-key"


def test_optional_argument_passed_as_null_is_not_forwarded(load_server):
    server = load_server()

    call(server, "list_services", {"limit": None, "search": "yoga"})

    [forwarded] = gateway_calls("tools/call")
    assert forwarded["body"]["params"]["arguments"] == {"search": "yoga"}


def test_text_blocks_are_joined_by_newlines_and_other_blocks_are_dropped(load_server):
    FakeGateway.call_result = {
        "content": [
            {"type": "text", "text": "first"},
            {"type": "image", "data": "aGk=", "mimeType": "image/png"},
            {"type": "text"},
            {"type": "text", "text": "last"},
        ]
    }
    server = load_server()

    _, structured = call(server, "get_account", {})

    assert structured == {"result": "first\n\nlast"}


def test_reply_without_text_is_returned_as_the_whole_json_answer(load_server):
    FakeGateway.call_result = {"content": [{"type": "image", "data": "aGk=", "mimeType": "image/png"}]}
    server = load_server()

    _, structured = call(server, "get_account", {})

    answer = json.loads(structured["result"])
    assert answer == {"jsonrpc": "2.0", "id": 3, "result": FakeGateway.call_result}


def test_gateway_error_on_a_call_is_a_tool_error(load_server):
    server = load_server()
    FakeGateway.status = {"tools/call": 500}

    with pytest.raises(ToolError, match="500 Internal Server Error"):
        call(server, "get_account", {})


def test_missing_required_argument_is_refused_before_the_gateway(load_server):
    server = load_server()

    with pytest.raises(ToolError, match="service_id"):
        call(server, "create_booking", {"note": "first visit"})

    assert gateway_calls("tools/call") == []


@pytest.mark.parametrize("missing", ["CALENDESK_API_KEY", "CALENDESK_TENANT"])
def test_import_without_credentials_exits_before_any_gateway_call(load_server, monkeypatch, capsys, missing):
    monkeypatch.setenv(missing, "")

    with pytest.raises(SystemExit) as exit_info:
        load_server()

    assert exit_info.value.code == 1
    assert "CALENDESK_API_KEY and CALENDESK_TENANT environment variables are required" in capsys.readouterr().err
    assert FakeGateway.requests == []


def test_import_when_the_gateway_is_unreachable_exits(load_server, monkeypatch, capsys):
    monkeypatch.setenv("CALENDESK_GATEWAY_URL", "http://127.0.0.1:9")

    with pytest.raises(SystemExit) as exit_info:
        load_server()

    assert exit_info.value.code == 1
    assert "Cannot connect to Calendesk gateway at http://127.0.0.1:9" in capsys.readouterr().err


@pytest.mark.parametrize("method", ["initialize", "tools/list"])
def test_import_when_the_gateway_refuses_exits_with_a_credentials_hint(load_server, capsys, method):
    FakeGateway.status = {method: 401}

    with pytest.raises(SystemExit) as exit_info:
        load_server()

    assert exit_info.value.code == 1
    assert "Gateway returned 401. Check your CALENDESK_API_KEY and CALENDESK_TENANT." in capsys.readouterr().err


def test_import_when_the_tool_list_is_not_json_exits(load_server, capsys):
    FakeGateway.raw_body = {"tools/list": b"not json"}

    with pytest.raises(SystemExit) as exit_info:
        load_server()

    assert exit_info.value.code == 1
    assert "Failed to initialize:" in capsys.readouterr().err


def test_main_serves_over_stdio(load_server, monkeypatch):
    server = load_server()
    runs = []
    monkeypatch.setattr(server.mcp, "run", lambda **kwargs: runs.append(kwargs))

    server.main()

    assert runs == [{"transport": "stdio"}]
