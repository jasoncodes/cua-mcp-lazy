from __future__ import annotations

import asyncio
import os
import sys
from io import BytesIO
from pathlib import Path

import pytest

from cua_mcp_lazy.cache import WrapperCache
from cua_mcp_lazy.process import ProcessManager
from cua_mcp_lazy.proxy import LazyMcpProxy


FAKE_SERVER = Path(__file__).with_name("fake_mcp_server.py")


def make_proxy(tmp_path, marker: Path, idle_timeout: float = 60.0, debug_traffic: bool = False) -> LazyMcpProxy:
    command = [sys.executable, str(FAKE_SERVER)]
    cache = WrapperCache.for_command(command, tmp_path)
    process = ProcessManager(command, cache.log_path, idle_timeout=idle_timeout, debug_traffic=debug_traffic)
    os.environ["FAKE_MCP_MARKER"] = str(marker)
    os.environ.pop("FAKE_MCP_INPUT_LOG", None)
    os.environ.pop("FAKE_MCP_UNSUPPORTED_DISCOVERY", None)
    os.environ.pop("FAKE_MCP_JSON_LINES", None)
    os.environ.pop("FAKE_MCP_LARGE_TOOL_RESPONSE", None)
    return LazyMcpProxy(cache, process)


@pytest.mark.asyncio
async def test_cached_discovery_does_not_spawn_child(tmp_path) -> None:
    marker = tmp_path / "started.txt"
    proxy = make_proxy(tmp_path, marker)
    proxy.cache.remember_result("tools/list", {"tools": [{"name": "cached"}]})

    response = await proxy.handle_client_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})

    assert response == {"jsonrpc": "2.0", "id": 1, "result": {"tools": [{"name": "cached"}]}}
    assert not marker.exists()


@pytest.mark.asyncio
async def test_live_tool_call_starts_child_and_proxies_response(tmp_path) -> None:
    marker = tmp_path / "started.txt"
    proxy = make_proxy(tmp_path, marker)
    await proxy.handle_client_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})

    response = await proxy.handle_client_message(
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "calculator_smoke"}}
    )

    assert response == {
        "jsonrpc": "2.0",
        "id": 2,
        "result": {"content": [{"type": "text", "text": "3"}]},
    }
    assert marker.read_text(encoding="utf-8") == "started\n"
    assert proxy.cache.has_result("tools/list")
    await proxy.process.stop()


@pytest.mark.asyncio
async def test_live_tool_call_accepts_large_json_line_response(tmp_path) -> None:
    marker = tmp_path / "started.txt"
    proxy = make_proxy(tmp_path, marker)
    os.environ["FAKE_MCP_JSON_LINES"] = "1"
    os.environ["FAKE_MCP_LARGE_TOOL_RESPONSE"] = "1"
    await proxy.handle_client_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})

    response = await proxy.handle_client_message(
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "large_response"}}
    )

    assert response is not None
    assert len(response["result"]["content"][0]["text"]) == 100_000
    await proxy.process.stop()


@pytest.mark.asyncio
async def test_cold_cache_discovery_starts_child_and_writes_cache(tmp_path) -> None:
    marker = tmp_path / "started.txt"
    proxy = make_proxy(tmp_path, marker)

    response = await proxy.handle_client_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})

    assert response is not None
    assert response["result"]["serverInfo"]["name"] == "fake-cua"
    assert marker.exists()
    assert proxy.cache.has_result("initialize")
    await proxy.process.stop()


@pytest.mark.asyncio
async def test_wrapped_command_failure_returns_mcp_error(tmp_path) -> None:
    cache = WrapperCache.for_command(["/definitely/not/a/real/command"], tmp_path)
    process = ProcessManager(cache.command, cache.log_path, idle_timeout=60)
    proxy = LazyMcpProxy(cache, process)

    response = await proxy.handle_client_message({"jsonrpc": "2.0", "id": 1, "method": "tools/call"})

    assert response is not None
    assert response["id"] == 1
    assert response["error"]["code"] == -32000
    assert "Wrapped MCP command failed" in response["error"]["message"]


@pytest.mark.asyncio
async def test_idle_shutdown_terminates_child(tmp_path) -> None:
    marker = tmp_path / "started.txt"
    proxy = make_proxy(tmp_path, marker, idle_timeout=0.1)
    await proxy.handle_client_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})

    assert proxy.process.process is not None
    pid = proxy.process.process.pid
    await asyncio.sleep(0.5)

    assert proxy.process.process.returncode is not None
    assert pid


@pytest.mark.asyncio
async def test_live_call_after_idle_reinitializes_new_child(tmp_path) -> None:
    marker = tmp_path / "started.txt"
    proxy = make_proxy(tmp_path, marker, idle_timeout=0.1)
    await proxy.handle_client_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    await proxy.handle_client_message({"jsonrpc": "2.0", "method": "notifications/initialized"})
    await proxy.handle_client_message(
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "calculator_smoke"}}
    )
    first_pid = proxy.process.process.pid
    await asyncio.sleep(0.5)

    response = await proxy.handle_client_message(
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "calculator_smoke"}}
    )

    assert response is not None
    assert response["result"]["content"][0]["text"] == "3"
    assert proxy.process.process.pid != first_pid
    assert marker.read_text(encoding="utf-8").count("started") == 2
    await proxy.process.stop()


@pytest.mark.asyncio
async def test_child_process_receives_json_lines_not_content_length(tmp_path) -> None:
    marker = tmp_path / "started.txt"
    input_log = tmp_path / "child-input.log"
    proxy = make_proxy(tmp_path, marker)
    os.environ["FAKE_MCP_INPUT_LOG"] = str(input_log)

    await proxy.handle_client_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})

    first_line = input_log.read_bytes().splitlines()[0]
    assert first_line.startswith(b'{"jsonrpc"')
    assert b"Content-Length" not in first_line
    await proxy.process.stop()


@pytest.mark.asyncio
async def test_client_response_without_method_is_not_sent_to_child(tmp_path) -> None:
    marker = tmp_path / "started.txt"
    proxy = make_proxy(tmp_path, marker)

    response = await proxy.handle_client_message({"jsonrpc": "2.0", "id": 99, "result": {}})

    assert response is None
    assert not marker.exists()


@pytest.mark.asyncio
async def test_cacheable_error_response_is_reused_without_respawning(tmp_path) -> None:
    marker = tmp_path / "started.txt"
    proxy = make_proxy(tmp_path, marker)
    os.environ["FAKE_MCP_UNSUPPORTED_DISCOVERY"] = "1"

    first = await proxy.handle_client_message({"jsonrpc": "2.0", "id": 1, "method": "prompts/list"})
    await proxy.process.stop()
    second = await proxy.handle_client_message({"jsonrpc": "2.0", "id": 2, "method": "prompts/list"})

    assert first is not None
    assert first["error"]["code"] == -32601
    assert second is not None
    assert second["id"] == 2
    assert second["error"]["code"] == -32601
    assert marker.read_text(encoding="utf-8").count("started") == 1


@pytest.mark.asyncio
async def test_traffic_debug_logging_is_off_by_default(tmp_path) -> None:
    marker = tmp_path / "started.txt"
    proxy = make_proxy(tmp_path, marker)

    await proxy.handle_client_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    await proxy.process.stop()

    assert "traffic " not in proxy.cache.log_path.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_traffic_debug_logging_records_proxy_boundaries(tmp_path) -> None:
    marker = tmp_path / "started.txt"
    proxy = make_proxy(tmp_path, marker, debug_traffic=True)

    await proxy.handle_client_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    response = await proxy.handle_client_message(
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "calculator_smoke"}}
    )
    await proxy.process.stop()

    assert response is not None
    log = proxy.cache.log_path.read_text(encoding="utf-8")
    assert 'traffic wrapper->child: {"id":1,"jsonrpc":"2.0","method":"initialize"' in log
    assert 'traffic child->wrapper: {"id":1,"jsonrpc":"2.0","result"' in log
    assert 'traffic wrapper->child: {"id":"__cua_mcp_lazy_tools/list__"' in log
    assert 'traffic wrapper->child: {"id":2,"jsonrpc":"2.0","method":"tools/call"' in log
    assert 'traffic child->wrapper: {"id":2,"jsonrpc":"2.0","result"' in log


@pytest.mark.asyncio
async def test_run_writes_json_lines_to_client(tmp_path) -> None:
    marker = tmp_path / "started.txt"
    proxy = make_proxy(tmp_path, marker)
    proxy.cache.remember_result("initialize", {"serverInfo": {"name": "cached"}, "capabilities": {}})
    stdin = BytesIO(b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}\n')
    stdout = BytesIO()

    await proxy.run(stdin, stdout)

    assert stdout.getvalue() == (
        b'{"jsonrpc":"2.0","id":1,"result":{"serverInfo":{"name":"cached"},"capabilities":{}}}\n'
    )
