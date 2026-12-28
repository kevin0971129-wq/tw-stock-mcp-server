"""MCP server：工具註冊、透過 MCP 協定呼叫、stdio 實際啟動。"""

import os
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.shared.memory import create_connected_server_and_client_session

import tw_stock_mcp
from tw_stock_mcp import server

pytestmark = pytest.mark.anyio

EXPECTED = {
    "get_monthly_revenue",
    "screen_revenue_momentum",
    "get_price_history",
    "get_institutional_flows",
    "get_market_summary",
    "get_major_announcements",
    "export_announcements_json",
}


def test_package_importable():
    assert tw_stock_mcp.__version__


async def test_fastmcp_registers_all_seven_tools():
    tools = await server.mcp.list_tools()
    assert {t.name for t in tools} == EXPECTED
    assert set(server.TOOL_NAMES) == EXPECTED
    for t in tools:
        assert t.description and len(t.description) > 40  # 有中文說明讓 Claude 知道何時呼叫


async def test_call_tools_over_mcp_protocol(service):
    server.set_service(service)
    try:
        async with create_connected_server_and_client_session(server.mcp._mcp_server) as client:
            listed = await client.list_tools()
            assert {t.name for t in listed.tools} == EXPECTED
            schema = next(t for t in listed.tools if t.name == "get_monthly_revenue").inputSchema
            assert "stock_id" in schema["properties"] and "stock_id" in schema.get("required", [])
            screen = next(t for t in listed.tools if t.name == "screen_revenue_momentum")
            assert screen.inputSchema["properties"]["min_revenue"]["default"] == 100_000
            assert "去年同月" in screen.description

            res = await client.call_tool("screen_revenue_momentum", {"min_revenue": 0})
            assert not res.isError
            assert res.structuredContent["criteria"]["min_revenue_thousand"] == 0

            res = await client.call_tool("get_market_summary", {})
            assert not res.isError
            assert res.structuredContent["date"] == "2026-09-24"

            res = await client.call_tool("get_price_history", {"stock_id": "9999"})
            assert res.isError
            assert "資料來源錯誤" in res.content[0].text and "9999" in res.content[0].text

            res = await client.call_tool("get_price_history", {"stock_id": "abc"})
            assert res.isError and "參數錯誤" in res.content[0].text
    finally:
        server.set_service(None)


async def test_stdio_server_starts_and_lists_tools(tmp_path):
    """真的用 stdio 啟動 `python -m tw_stock_mcp`，以 MCP client 連線並列出工具（不會連外網）。"""
    env = dict(os.environ)
    env["TW_STOCK_MCP_DATA_DIR"] = str(tmp_path)
    params = StdioServerParameters(command=sys.executable, args=["-m", "tw_stock_mcp"], env=env,
                                   cwd=str(Path(__file__).resolve().parents[1]))
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            assert init.serverInfo.name == "tw-stock"
            tools = await session.list_tools()
            assert {t.name for t in tools.tools} == EXPECTED
