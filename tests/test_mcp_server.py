"""MCP 工具契约与真实 stdio 客户端测试（源码模式）。"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

from fastmcp import Client
from fastmcp.client.transports import StdioTransport

from manctimemcp.config import Settings
from manctimemcp.server import create_server
from synth import fixed_sample_builder

EXPECTED_TOOLS = {
    "get_daily_overview",
    "get_browser_summary",
    "get_window_title_usage",
    "get_activity_breakdown",
    "get_data_range",
    "get_time_summary",
    "get_application_usage",
    "get_website_usage",
    "get_document_usage",
    "get_tag_summary",
    "get_activity_timeline",
    "search_activities",
}
ENTRY = Path(__file__).resolve().parent / "stdio_server_entry.py"

SAMPLE_START = "2026-12-24T09:00:00"
SAMPLE_END = "2026-12-24T10:00:00"

TOOL_CALLS: list[tuple[str, dict]] = [
    ("get_daily_overview", {"date": "2026-12-24"}),
    ("get_browser_summary", {"start": SAMPLE_START, "end": SAMPLE_END}),
    ("get_window_title_usage", {"start": SAMPLE_START, "end": SAMPLE_END}),
    ("get_activity_breakdown", {"start": SAMPLE_START, "end": SAMPLE_END, "group_by": ["tags"]}),
    ("get_data_range", {}),
    (
        "get_time_summary",
        {"start": SAMPLE_START, "end": SAMPLE_END, "bucket": "total"},
    ),
    ("get_application_usage", {"start": SAMPLE_START, "end": SAMPLE_END}),
    ("get_website_usage", {"start": SAMPLE_START, "end": SAMPLE_END}),
    ("get_document_usage", {"start": SAMPLE_START, "end": SAMPLE_END}),
    ("get_tag_summary", {"start": SAMPLE_START, "end": SAMPLE_END}),
    ("get_activity_timeline", {"start": SAMPLE_START, "end": SAMPLE_END}),
    (
        "search_activities",
        {"start": SAMPLE_START, "end": SAMPLE_END, "keyword": "docx"},
    ),
]


async def _list_and_call_in_memory(db_path: Path) -> tuple[list, dict[str, dict]]:
    server = create_server(Settings(db_path=db_path))
    tools = []
    results: dict[str, dict] = {}
    async with Client(server) as client:
        tool_list = await client.list_tools()
        tools = list(tool_list)
        for name, arguments in TOOL_CALLS:
            result = await client.call_tool(name, arguments)
            assert result.data is not None
            results[name] = result.data
            assert result.is_error is False
        bad = await client.call_tool(
            "get_time_summary", {"start": "bad-date", "end": SAMPLE_END}
        )
        results["__bad__"] = bad.data
    return tools, results


async def _list_and_call_stdio(db_path: Path) -> tuple[list, dict[str, dict]]:
    transport = StdioTransport(
        command=sys.executable,
        args=[str(ENTRY), "--db-path", str(db_path)],
    )
    tools: list = []
    results: dict[str, dict] = {}
    async with Client(transport) as client:
        tools = list(await client.list_tools())
        for name, arguments in TOOL_CALLS:
            result = await client.call_tool(name, arguments)
            assert result.data is not None
            results[name] = result.data
            assert result.is_error is False
        bad = await client.call_tool(
            "get_time_summary", {"start": "bad-date", "end": SAMPLE_END}
        )
        results["__bad__"] = bad.data
    return tools, results


def _assert_contract(tools: list, results: dict[str, dict]) -> None:
    names = {tool.name for tool in tools}
    assert names == EXPECTED_TOOLS
    assert results["get_daily_overview"]["ok"]
    assert "browser" in results["get_browser_summary"]
    assert results["get_window_title_usage"]["ok"]
    assert sum(row["active_seconds"] for row in results["get_activity_breakdown"]["items"]) == 3000
    for tool in tools:
        description = tool.description or ""
        for keyword in ("输入", "统计口径", "隐私限制", "适用场景"):
            assert keyword in description
        assert tool.annotations is not None
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.idempotent_hint is True
        assert tool.annotations.open_world_hint is False

    tools_by_name = {tool.name: tool for tool in tools}
    range_schema = tools_by_name["get_data_range"].input_schema
    assert range_schema.get("properties", {}) == {}
    summary_schema = tools_by_name["get_time_summary"].input_schema
    assert set(summary_schema["required"]) == {"start", "end"}
    assert summary_schema["properties"]["bucket"]["default"] == "auto"
    search_schema = tools_by_name["search_activities"].input_schema
    assert set(search_schema["required"]) == {"start", "end", "keyword"}
    assert search_schema["properties"]["limit"]["default"] == 20
    assert search_schema["properties"]["offset"]["default"] == 0
    for tool_name in (
        "get_application_usage",
        "get_website_usage",
        "get_document_usage",
        "get_tag_summary",
        "get_activity_timeline",
    ):
        schema = tools_by_name[tool_name].input_schema
        assert set(schema["required"]) == {"start", "end"}
        assert schema["properties"]["limit"]["default"] == 20
        assert schema["properties"]["offset"]["default"] == 0

    data_range = results["get_data_range"]
    assert data_range["ok"] is True
    assert len(data_range["items"]) == 5
    summary = results["get_time_summary"]
    assert summary["ok"] is True
    assert summary["total"] == {
        "active_seconds": 3000,
        "away_seconds": 600,
        "uncovered_seconds": 0,
    }
    apps = results["get_application_usage"]
    assert apps["items"] == [
        {"application": "A", "active_seconds": 1500, "share_of_active": 0.5}
    ]
    documents = results["get_document_usage"]
    assert documents["items"][0]["filename"] == "D.docx"
    tags = results["get_tag_summary"]
    assert tags["items"][0]["tags"] == ["T"]
    timeline = results["get_activity_timeline"]
    assert timeline["items"][0]["documents"] == ["D.docx"]
    search = results["search_activities"]
    assert search["items"][0]["document"] == "D.docx"
    assert search["items"][0]["source"]["timeline"] == "documents"
    bad = results["__bad__"]
    assert bad["ok"] is False
    assert bad["error"]["code"] == "invalid_argument"
    assert bad["warnings"] == []
    # 输出为结构化 JSON 文本且不含非协议杂音
    for payload in results.values():
        json.dumps(payload, ensure_ascii=False)


def test_tools_in_memory(tmp_path: Path) -> None:
    db_path = fixed_sample_builder(tmp_path / "fixed.db").build()
    tools, results = asyncio.run(_list_and_call_in_memory(db_path))
    _assert_contract(tools, results)


def test_tools_via_real_stdio_client(tmp_path: Path) -> None:
    db_path = fixed_sample_builder(tmp_path / "fixed.db").build()
    tools, results = asyncio.run(_list_and_call_stdio(db_path))
    _assert_contract(tools, results)


def test_stdio_server_stdout_is_protocol_only(tmp_path: Path) -> None:
    db_path = fixed_sample_builder(tmp_path / "fixed.db").build()
    process = subprocess.run(
        [sys.executable, str(ENTRY), "--db-path", str(db_path)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=30,
    )
    # stdin 关闭后进程应退出；stdout 不应有横幅、日志或提示文本
    assert process.returncode == 0
    assert process.stdout.strip() == b""
    assert b"Starting MCP server" not in process.stdout
