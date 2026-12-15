"""The tools through the MCP protocol, with the mcp 2.x in-memory client.

The other tests call the tool functions directly. These tests go through
MCPServer: tool registration, argument validation and result encoding.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from mcp import Client

from ddb_explorer_mcp import __version__

READ_TOOLS = {
    "batch_get_item",
    "describe_table",
    "get_indexes",
    "get_item",
    "list_tables",
    "query",
    "sample_items",
    "scan",
}

# "legacy" is the initialize handshake that 1.x clients use; "auto" is the
# 2026-07-28 protocol, with a fallback to the handshake.
MODES = ["legacy", "auto"]


def _run(srv, mode, body):
    async def go():
        async with Client(srv.mcp, mode=mode) as client:
            return await body(client)

    return asyncio.run(go())


def _json(result) -> dict:
    assert len(result.content) == 1
    return json.loads(result.content[0].text)


@pytest.mark.parametrize("mode", MODES)
def test_server_reports_name_and_package_version(ddb, mode):
    async def body(client):
        return client.server_info

    info = _run(ddb, mode, body)
    assert info.name == "ddb-explorer"
    assert info.version == __version__


@pytest.mark.parametrize("mode", MODES)
def test_only_read_tools_are_registered(ddb, mode):
    async def body(client):
        return await client.list_tools()

    tools = _run(ddb, mode, body).tools
    assert {t.name for t in tools} == READ_TOOLS


@pytest.mark.parametrize("mode", MODES)
def test_tool_schema_keeps_required_arguments(ddb, mode):
    async def body(client):
        return await client.list_tools()

    tools = {t.name: t for t in _run(ddb, mode, body).tools}
    assert sorted(tools["query"].input_schema["required"]) == [
        "expression_attribute_values",
        "key_condition_expression",
        "table_name",
    ]
    assert tools["get_item"].input_schema["required"] == ["table_name", "key"]


@pytest.mark.parametrize("mode", MODES)
def test_call_tool_returns_json_text(ddb, orders_table, mode):
    async def body(client):
        return await client.call_tool("list_tables", {})

    result = _run(ddb, mode, body)
    assert result.is_error is False
    assert _json(result)["tables"] == ["orders"]


@pytest.mark.parametrize("mode", MODES)
def test_call_tool_with_arguments(ddb, orders_table, mode):
    async def body(client):
        return await client.call_tool(
            "get_item", {"table_name": "orders", "key": {"pk": "USER#0", "sk": "ORDER#000"}}
        )

    out = _json(_run(ddb, mode, body))
    assert out["found"] is True
    assert out["item"]["amount"] == 100


@pytest.mark.parametrize("mode", MODES)
def test_aws_error_is_a_structured_result(ddb, mode):
    async def body(client):
        return await client.call_tool("describe_table", {"table_name": "does-not-exist"})

    out = _json(_run(ddb, mode, body))
    assert out["error"] is True
    assert out["code"] == "ResourceNotFoundException"


@pytest.mark.parametrize("mode", MODES)
def test_missing_required_argument_is_an_error_result(ddb, mode):
    async def body(client):
        return await client.call_tool("query", {"table_name": "orders"})

    result = _run(ddb, mode, body)
    assert result.is_error is True
    assert "key_condition_expression" in result.content[0].text


@pytest.mark.parametrize("mode", MODES)
def test_write_tool_does_not_exist(ddb, mode):
    async def body(client):
        return await client.call_tool("put_item", {"table_name": "orders", "item": {}})

    result = _run(ddb, mode, body)
    assert result.is_error is True
    assert "Unknown tool" in result.content[0].text
