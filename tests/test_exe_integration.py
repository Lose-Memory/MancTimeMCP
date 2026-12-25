"""打包 EXE 端到端测试（真实 stdio、配置定位、双客户端与退出行为）。"""

from __future__ import annotations

import asyncio
import json
import shutil
import sqlite3
import subprocess
import threading
import time
from pathlib import Path

import pytest
from fastmcp import Client
from fastmcp.client.transports import StdioTransport

from manctimemcp.config import default_db_path
from synth import SynthBuilder, fixed_sample_builder

from test_mcp_server import EXPECTED_TOOLS, SAMPLE_END, SAMPLE_START, TOOL_CALLS, _assert_contract

EXE_PATH = Path(__file__).resolve().parents[1] / "dist" / "ManicTimeMCP.exe"
pytestmark = pytest.mark.skipif(
    not EXE_PATH.is_file(), reason="需要先构建 dist/ManicTimeMCP.exe"
)


def _prepare_exe_env(
    tmp_path: Path, *, include_window_titles: bool = False
) -> tuple[Path, Path, Path]:
    exe_dir = tmp_path / "含 空格 目录" / "程序 目录"
    exe_dir.mkdir(parents=True)
    cwd_dir = tmp_path / "另一个 工作目录"
    cwd_dir.mkdir(parents=True)
    db_path = fixed_sample_builder(tmp_path / "数据 目录" / "ManicTime Reports.db").build()
    exe = exe_dir / "ManicTimeMCP.exe"
    shutil.copy2(EXE_PATH, exe)
    config = f"[database]\npath = '{db_path}'\n"
    if include_window_titles:
        config += "[privacy]\ninclude_window_titles = true\n"
    (exe_dir / "config.toml").write_text(config, encoding="utf-8")
    return exe, cwd_dir, db_path


async def _run_all_tools(exe: Path, cwd: Path) -> tuple[list, dict[str, dict]]:
    transport = StdioTransport(
        command=str(exe), args=[], cwd=str(cwd), keep_alive=False
    )
    tools: list = []
    results: dict[str, dict] = {}
    async with Client(transport) as client:
        tools = list(await client.list_tools())
        for name, arguments in TOOL_CALLS:
            result = await client.call_tool(name, arguments)
            assert result.is_error is False
            assert result.data is not None
            results[name] = result.data
        bad = await client.call_tool(
            "get_time_summary", {"start": "bad-date", "end": SAMPLE_END}
        )
        results["__bad__"] = bad.data
    return tools, results


def test_exe_all_tools_with_config_beside_exe(tmp_path: Path) -> None:
    exe, cwd, _ = _prepare_exe_env(tmp_path)
    tools, results = asyncio.run(_run_all_tools(exe, cwd))
    _assert_contract(tools, results)


def test_exe_window_title_opt_in(tmp_path: Path) -> None:
    exe, cwd, _ = _prepare_exe_env(tmp_path, include_window_titles=True)

    async def run() -> dict:
        transport = StdioTransport(
            command=str(exe), args=[], cwd=str(cwd), keep_alive=False
        )
        async with Client(transport) as client:
            timeline = await client.call_tool(
                "get_activity_breakdown",
                {"group_by": ["application", "window_title"], "start": SAMPLE_START, "end": SAMPLE_END},
            )
            search = await client.call_tool(
                "search_activities",
                {"start": SAMPLE_START, "end": SAMPLE_END, "keyword": "window"},
            )
            return {"timeline": timeline.data, "search": search.data}

    result = asyncio.run(run())
    assert result["timeline"]["items"][0]["window_title"] == "A - Window"
    assert result["search"]["items"][0]["matched_fields"] == ["window_title"]


def test_exe_privacy_and_logs_no_leak(tmp_path: Path) -> None:
    exe_dir = tmp_path / "隐私 测试"
    exe_dir.mkdir()
    exe = exe_dir / "ManicTimeMCP.exe"
    shutil.copy2(EXE_PATH, exe)
    builder = SynthBuilder(tmp_path / "privacy.db")
    builder.add_all_timelines()
    builder.add_app_group(1, "Editor")
    builder.add_active("2026-07-05 09:00:00", "2026-07-05 09:30:00")
    builder.add_activity(
        "applications",
        "2026-07-05 09:00:00",
        "2026-07-05 09:30:00",
        name=(
            r"C:\Users\Alice\secret\doc.docx https://x.com/a?token=TOPSECRET "
            "alice@example.com Bearer abcdef123456"
        ),
        group_id=1,
    )
    db_path = builder.build()
    (exe_dir / "config.toml").write_text(
        f"[database]\npath = '{db_path}'\n[privacy]\ninclude_window_titles = true\n",
        encoding="utf-8",
    )
    log_path = tmp_path / "server_stderr.log"
    start, end = "2026-07-05T09:00:00", "2026-07-05T09:30:00"

    async def run() -> dict:
        transport = StdioTransport(
            command=str(exe),
            args=[],
            cwd=str(tmp_path),
            keep_alive=False,
            log_file=log_path,
        )
        async with Client(transport) as client:
            timeline = await client.call_tool(
                "get_activity_breakdown", {"group_by": ["application", "window_title", "filename"], "start": start, "end": end}
            )
            search = await client.call_tool(
                "search_activities",
                {"start": start, "end": end, "keyword": "Alice"},
            )
            return {"timeline": timeline.data, "search": search.data}

    result = asyncio.run(run())
    response_text = json.dumps(result, ensure_ascii=False)
    log_text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.exists() else ""
    for secret in ("Alice", "TOPSECRET", "alice@example.com", "abcdef123456"):
        assert secret not in response_text
        assert secret not in log_text
    assert "doc.docx" in response_text
    assert result["search"]["items"] == []

    config_path = exe_dir / "config.toml"
    base_config = config_path.read_text(encoding="utf-8")
    config_path.write_text(base_config + 'exclude_window_title_keywords = ["DOC.docx"]\n',
                           encoding="utf-8")
    filtered = asyncio.run(run())
    assert not filtered["timeline"]["items"][0].get("window_title")
    config_path.write_text(base_config, encoding="utf-8")

    with (exe_dir / "config.toml").open("a", encoding="utf-8") as config:
        config.write('exclude_window_title_apps = ["Editor"]\n')
    filtered = asyncio.run(run())
    item = filtered["timeline"]["items"][0]
    assert item["application"] == "Editor"
    assert not item.get("window_title")


def test_exe_ignores_cwd_config(tmp_path: Path) -> None:
    exe_dir = tmp_path / "空 程序目录"
    exe_dir.mkdir()
    exe = exe_dir / "ManicTimeMCP.exe"
    shutil.copy2(EXE_PATH, exe)
    cwd = tmp_path / "带 无效配置 的工作目录"
    cwd.mkdir()
    (cwd / "config.toml").write_text("[database\nbroken", encoding="utf-8")

    async def run() -> dict:
        transport = StdioTransport(
            command=str(exe), args=[], cwd=str(cwd), keep_alive=False
        )
        async with Client(transport) as client:
            result = await client.call_tool("get_time_summary", {"start": SAMPLE_START, "end": SAMPLE_END})
            return result.data

    data = asyncio.run(run())
    assert isinstance(data, dict) and "ok" in data


def test_exe_invalid_config_beside_exe_fails_startup(tmp_path: Path) -> None:
    exe_dir = tmp_path / "坏 配置目录"
    exe_dir.mkdir()
    exe = exe_dir / "ManicTimeMCP.exe"
    shutil.copy2(EXE_PATH, exe)
    (exe_dir / "config.toml").write_text("[database\nbroken", encoding="utf-8")
    cwd = tmp_path / "其他 目录"
    cwd.mkdir()
    process = subprocess.run(
        [str(exe)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        cwd=str(cwd),
        timeout=60,
    )
    assert process.returncode == 2
    assert process.stdout == b""
    assert b"config.toml" in process.stderr


def test_exe_missing_database_reports_error_without_creating_file(tmp_path: Path) -> None:
    exe_dir = tmp_path / "缺 库 配置"
    exe_dir.mkdir()
    exe = exe_dir / "ManicTimeMCP.exe"
    shutil.copy2(EXE_PATH, exe)
    missing_db = tmp_path / "不存在的 目录" / "missing.db"
    (exe_dir / "config.toml").write_text(
        f"[database]\npath = '{missing_db}'\n", encoding="utf-8"
    )

    async def run() -> dict:
        transport = StdioTransport(
            command=str(exe), args=[], cwd=str(tmp_path), keep_alive=False
        )
        async with Client(transport) as client:
            result = await client.call_tool("get_time_summary", {"start": SAMPLE_START, "end": SAMPLE_END})
            return result.data

    data = asyncio.run(run())
    assert data["ok"] is False
    assert data["error"]["code"] == "database_unavailable"
    assert str(missing_db) not in json.dumps(data, ensure_ascii=False)
    assert not missing_db.exists()


def test_default_database_fallback_when_no_config() -> None:
    if not default_db_path().is_file():
        pytest.skip("本机没有默认 ManicTime 数据库")
    import tempfile

    with tempfile.TemporaryDirectory() as directory:
        exe_dir = Path(directory) / "exe"
        exe_dir.mkdir()
        exe = exe_dir / "ManicTimeMCP.exe"
        shutil.copy2(EXE_PATH, exe)
        cwd = Path(directory) / "cwd"
        cwd.mkdir()

        async def run() -> dict:
            transport = StdioTransport(
                command=str(exe), args=[], cwd=str(cwd), keep_alive=False
            )
            async with Client(transport) as client:
                result = await client.call_tool("get_time_summary", {"start": SAMPLE_START, "end": SAMPLE_END})
                return result.data

        data = asyncio.run(run())
        assert data["ok"] is True
        assert "active_seconds" in data["total"]


def test_exe_protocol_clean_and_exit_on_stdin_close(tmp_path: Path) -> None:
    exe, cwd, _ = _prepare_exe_env(tmp_path)
    process = subprocess.Popen(
        [str(exe)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(cwd),
    )
    assert process.stdin is not None and process.stdout is not None
    try:
        init_request = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "raw-test", "version": "1.0"},
            },
        }
        process.stdin.write((json.dumps(init_request) + "\n").encode("utf-8"))
        process.stdin.flush()
        init_line = process.stdout.readline()
        init_message = json.loads(init_line)
        assert init_message["result"]["serverInfo"]["name"] == "ManicTime MCP"
        instructions = init_message["result"]["instructions"]
        assert "manictime_official" in instructions
        assert all(name in instructions for name in EXPECTED_TOOLS)
        assert init_message["result"]["serverInfo"]["version"] == "0.3.0"

        process.stdin.write(
            (json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n").encode(
                "utf-8"
            )
        )
        process.stdin.write(
            (json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}) + "\n").encode(
                "utf-8"
            )
        )
        process.stdin.flush()
        tools_line = process.stdout.readline()
        tools_message = json.loads(tools_line)
        names = {tool["name"] for tool in tools_message["result"]["tools"]}
        assert names == EXPECTED_TOOLS

        # 空闲时不应有服务器主动发出的消息（无轮询输出）
        idle_lines: list[bytes] = []

        def read_idle() -> None:
            try:
                idle_lines.append(process.stdout.readline())  # type: ignore[union-attr]
            except ValueError:
                pass

        reader = threading.Thread(target=read_idle, daemon=True)
        reader.start()
        time.sleep(1.0)
        assert idle_lines == []

        started = time.perf_counter()
        process.stdin.close()
        returncode = process.wait(timeout=15)
        elapsed = time.perf_counter() - started
        assert returncode == 0
        assert elapsed < 10
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)


def test_exe_two_clients_and_release_connections(tmp_path: Path) -> None:
    exe, cwd, db_path = _prepare_exe_env(tmp_path)
    args = {"start": SAMPLE_START, "end": SAMPLE_END, "bucket": "total"}

    async def run() -> None:
        transport_one = StdioTransport(
            command=str(exe), args=[], cwd=str(cwd), keep_alive=False
        )
        transport_two = StdioTransport(
            command=str(exe), args=[], cwd=str(cwd), keep_alive=False
        )
        async with Client(transport_one) as client_one:
            first = await client_one.call_tool("get_time_summary", args)
            assert first.data["total"]["active_seconds"] == 3000

            async with Client(transport_two) as client_two:
                second = await client_two.call_tool("get_time_summary", args)
                assert second.data["total"]["active_seconds"] == 3000

            # 关闭第二个客户端后，第一个仍可查询
            after_close = await client_one.call_tool("get_time_summary", {"start": SAMPLE_START, "end": SAMPLE_END})
            assert after_close.data["ok"] is True

            # 查询完成后不持有数据库连接：应能立即取得排他锁
            locker = sqlite3.connect(str(db_path), timeout=0.5)
            try:
                locker.execute("BEGIN EXCLUSIVE")
                locker.rollback()
            finally:
                locker.close()

    asyncio.run(run())
