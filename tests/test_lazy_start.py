from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

import pytest

from cua_mcp_lazy.config import AppConfig, HostConfig, Settings
from cua_mcp_lazy import proxy as proxy_module
from cua_mcp_lazy.proxy import LazyMcpProxy, _compare_tool_schemas


FAKE_SERVER = Path(__file__).with_name("fake_mcp_server.py")
FAKE_UPDATE = Path(__file__).with_name("fake_update_command.py")


def make_config(tmp_path: Path, hosts: list[tuple[str, list[str], list[str] | None]] | None = None) -> AppConfig:
    if hosts is None:
        command = [sys.executable, str(FAKE_SERVER)]
        hosts = [("test32", command, None), ("test64", command, None)]
    return AppConfig(
        path=tmp_path / "config.toml",
        settings=Settings(cache_dir=tmp_path / "cache"),
        hosts=[HostConfig(alias=alias, command=command, update_command=update) for alias, command, update in hosts],
    )


def make_proxy(tmp_path: Path, hosts=None) -> LazyMcpProxy:
    os.environ.pop("FAKE_MCP_UNSUPPORTED_DISCOVERY", None)
    os.environ.pop("FAKE_MCP_SCHEMA_VARIANT", None)
    os.environ.pop("FAKE_MCP_DELAY", None)
    os.environ.pop("FAKE_MCP_VERSION", None)
    os.environ.pop("FAKE_MCP_TOOLS_FAIL_FILE", None)
    os.environ.pop("FAKE_UPDATE_FAIL", None)
    return LazyMcpProxy.from_config(make_config(tmp_path, hosts))


async def initialize(proxy: LazyMcpProxy) -> dict:
    response = await proxy.handle_client_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "test"}},
        }
    )
    assert response is not None
    return response


async def stop(proxy: LazyMcpProxy) -> None:
    await asyncio.gather(*(host.stop() for host in proxy.hosts))


@pytest.mark.asyncio
async def test_cold_discovery_exposes_patched_tools_for_all_hosts(tmp_path) -> None:
    proxy = make_proxy(tmp_path)
    try:
        response = await initialize(proxy)
        tools = await proxy.handle_client_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})

        assert response["result"]["capabilities"]["tools"]["listChanged"] is True
        assert "list_hosts" in response["result"]["instructions"]
        assert tools is not None
        calculator = next(tool for tool in tools["result"]["tools"] if tool["name"] == "calculator_smoke")
        assert calculator["inputSchema"]["required"] == ["host"]
        assert calculator["inputSchema"]["properties"]["host"]["enum"] == ["test32", "test64"]
    finally:
        await stop(proxy)


@pytest.mark.asyncio
async def test_paginated_tools_are_aggregated_into_one_proxy_page(tmp_path) -> None:
    command = ["env", "FAKE_MCP_PAGINATED_TOOLS=1", sys.executable, str(FAKE_SERVER)]
    proxy = make_proxy(tmp_path, [("test32", command, None)])
    try:
        response = await proxy.handle_client_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})

        assert response is not None
        names = [tool["name"] for tool in response["result"]["tools"]]
        assert names == ["list_hosts", "check_host_update", "update_host", "calculator_smoke", "clipboard_smoke"]
        assert "nextCursor" not in proxy.hosts[0].cache.data["responses"]["tools/list"]["result"]
    finally:
        await stop(proxy)


@pytest.mark.asyncio
async def test_live_call_routes_host_and_strips_host_argument(tmp_path) -> None:
    proxy = make_proxy(tmp_path)
    try:
        await initialize(proxy)
        response = await proxy.handle_client_message(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "calculator_smoke", "arguments": {"host": "test64"}},
            }
        )
        assert response == {"jsonrpc": "2.0", "id": 2, "result": {"content": [{"type": "text", "text": "3"}]}}
    finally:
        await stop(proxy)


@pytest.mark.asyncio
async def test_missing_or_unknown_host_is_rejected(tmp_path) -> None:
    proxy = make_proxy(tmp_path)
    try:
        await initialize(proxy)
        for alias, message in [(None, "host is required"), ("missing", "unknown host")]:
            response = await proxy.handle_client_message(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "calculator_smoke", "arguments": ({"host": alias} if alias else {})},
                }
            )
            assert response is not None
            assert response["result"]["isError"] is True
            assert message in response["result"]["content"][0]["text"]
    finally:
        await stop(proxy)


@pytest.mark.asyncio
async def test_list_hosts_reports_online_state_and_version(tmp_path) -> None:
    proxy = make_proxy(tmp_path)
    try:
        await initialize(proxy)
        response = await proxy.handle_client_message(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "list_hosts", "arguments": {}}}
        )
        assert response is not None
        hosts = response["result"]["structuredContent"]["hosts"]
        assert {host["host"] for host in hosts} == {"test32", "test64"}
        assert all(host["online"] for host in hosts)
        assert all(host["version"] == "1.0" for host in hosts)
    finally:
        await stop(proxy)


@pytest.mark.asyncio
async def test_version_selects_canonical_and_incompatibility_is_reported(tmp_path) -> None:
    first = ["env", "FAKE_MCP_VERSION=1.2", "FAKE_MCP_SCHEMA_VARIANT=default", sys.executable, str(FAKE_SERVER)]
    second = ["env", "FAKE_MCP_VERSION=1.10", "FAKE_MCP_SCHEMA_VARIANT=different", sys.executable, str(FAKE_SERVER)]
    proxy = make_proxy(tmp_path, [("old", first, None), ("new", second, None)])
    try:
        await initialize(proxy)
        tools = await proxy.handle_client_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        assert tools is not None
        calculator = next(tool for tool in tools["result"]["tools"] if tool["name"] == "calculator_smoke")
        assert "expression" in calculator["inputSchema"]["properties"]
        hosts = await proxy.handle_client_message(
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "list_hosts", "arguments": {}}}
        )
        rows = hosts["result"]["structuredContent"]["hosts"]
        old = next(row for row in rows if row["host"] == "old")
        assert old["schema_compatible"] is False
        assert "input schema differs" in old["schema_issue"]
    finally:
        await stop(proxy)


@pytest.mark.asyncio
async def test_schema_change_queues_tools_changed_notification(tmp_path) -> None:
    first = ["env", "FAKE_MCP_VERSION=1.0", sys.executable, str(FAKE_SERVER)]
    proxy = make_proxy(tmp_path, [("old", first, None)])
    try:
        await initialize(proxy)
        proxy._take_notifications()
        raw_tools = proxy.hosts[0].cache.data["responses"]["tools/list"]["result"]["tools"]
        raw_tools[0]["inputSchema"]["properties"] = {"expression": {"type": "string"}}
        proxy.hosts[0].cache.data["responses"]["initialize"]["result"]["serverInfo"]["version"] = "2.0"
        proxy._recompute_compatibility()
        assert any(item["method"] == "notifications/tools/list_changed" for item in proxy._take_notifications())
    finally:
        await stop(proxy)


@pytest.mark.asyncio
async def test_host_input_collision_is_reported_and_tool_is_not_overwritten(tmp_path) -> None:
    command = ["env", "FAKE_MCP_SCHEMA_VARIANT=collision", sys.executable, str(FAKE_SERVER)]
    proxy = make_proxy(tmp_path, [("test32", command, None)])
    try:
        tools = await proxy.handle_client_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert tools is not None
        assert all(tool["name"] != "calculator_smoke" for tool in tools["result"]["tools"])
        hosts = await proxy.handle_client_message(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "list_hosts", "arguments": {}}}
        )
        assert hosts is not None
        assert "reserved input property 'host'" in proxy._schema_issues["tool:calculator_smoke"]
    finally:
        await stop(proxy)


@pytest.mark.asyncio
async def test_cold_discovery_has_one_overall_deadline(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(proxy_module, "DISCOVERY_TIMEOUT", 0.05)
    command = ["env", "FAKE_MCP_DELAY=0.2", sys.executable, str(FAKE_SERVER)]
    proxy = make_proxy(tmp_path, [("one", command, None), ("two", command, None)])
    started = asyncio.get_running_loop().time()
    try:
        tools = await proxy.handle_client_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        elapsed = asyncio.get_running_loop().time() - started
        assert tools is not None
        assert elapsed < 0.15
        assert [tool["name"] for tool in tools["result"]["tools"]] == ["list_hosts", "check_host_update", "update_host"]
    finally:
        await stop(proxy)


@pytest.mark.asyncio
async def test_failed_cold_discovery_retries_on_next_schema_request(tmp_path) -> None:
    marker = tmp_path / "fail-tools-list"
    marker.write_text("fail\n", encoding="utf-8")
    command = ["env", f"FAKE_MCP_TOOLS_FAIL_FILE={marker}", sys.executable, str(FAKE_SERVER)]
    proxy = make_proxy(tmp_path, [("unavailable", command, None)])
    try:
        first = await proxy.handle_client_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert first is not None
        assert [tool["name"] for tool in first["result"]["tools"]] == [
            "list_hosts",
            "check_host_update",
            "update_host",
        ]

        marker.unlink()
        second = await proxy.handle_client_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        assert second is not None
        assert any(tool["name"] == "calculator_smoke" for tool in second["result"]["tools"])
    finally:
        await stop(proxy)


@pytest.mark.asyncio
async def test_update_check_and_apply_use_base_update_command(tmp_path) -> None:
    update = [sys.executable, str(FAKE_UPDATE)]
    proxy = make_proxy(tmp_path, [("test32", [sys.executable, str(FAKE_SERVER)], update)])
    try:
        await initialize(proxy)
        checked = await proxy.handle_client_message(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "check_host_update", "arguments": {"host": "test32"}},
            }
        )
        assert checked is not None
        assert checked["result"]["structuredContent"]["update_available"] is True

        applied = await proxy.handle_client_message(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "update_host", "arguments": {"host": "test32"}},
            }
        )
        assert applied is not None
        assert applied["result"]["structuredContent"]["update_available"] is False
    finally:
        await stop(proxy)


@pytest.mark.asyncio
async def test_failed_update_preserves_cached_schema(tmp_path) -> None:
    update = ["env", "FAKE_UPDATE_FAIL=1", sys.executable, str(FAKE_UPDATE)]
    proxy = make_proxy(tmp_path, [("test32", [sys.executable, str(FAKE_SERVER)], update)])
    try:
        await initialize(proxy)
        response = await proxy.handle_client_message(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "update_host", "arguments": {"host": "test32"}},
            }
        )
        assert response is not None
        assert response["result"]["isError"] is True
        assert proxy.hosts[0].cache.has_result("tools/list")
    finally:
        await stop(proxy)


@pytest.mark.asyncio
async def test_failed_post_update_discovery_does_not_reactivate_old_schema(tmp_path) -> None:
    marker = tmp_path / "fail-tools-list"
    command = ["env", f"FAKE_MCP_TOOLS_FAIL_FILE={marker}", sys.executable, str(FAKE_SERVER)]
    update = ["env", f"FAKE_UPDATE_MARKER={marker}", sys.executable, str(FAKE_UPDATE)]
    proxy = make_proxy(tmp_path, [("test32", command, update)])
    try:
        await initialize(proxy)
        response = await proxy.handle_client_message(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "update_host", "arguments": {"host": "test32"}},
            }
        )
        assert response is not None
        assert response["result"]["isError"] is True
        assert proxy._canonical_runtime() is None
        assert proxy.hosts[0].stale_after_update is True
    finally:
        await stop(proxy)


def test_schema_comparison_ignores_order_of_set_like_keywords() -> None:
    first = {
        "calculator": {
            "type": "object",
            "required": ["alpha", "beta"],
            "properties": {"mode": {"enum": ["one", "two"]}},
        }
    }
    second = {
        "calculator": {
            "type": "object",
            "required": ["beta", "alpha"],
            "properties": {"mode": {"enum": ["two", "one"]}},
        }
    }

    assert _compare_tool_schemas(first, second) == []


@pytest.mark.asyncio
async def test_no_usable_host_exposes_diagnostics_only(tmp_path) -> None:
    command = ["/definitely/not/a/real/command"]
    proxy = make_proxy(tmp_path, [("unavailable", command, None)])
    tools = await proxy.handle_client_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})

    assert tools is not None
    assert [tool["name"] for tool in tools["result"]["tools"]] == ["list_hosts", "check_host_update", "update_host"]
    await stop(proxy)
