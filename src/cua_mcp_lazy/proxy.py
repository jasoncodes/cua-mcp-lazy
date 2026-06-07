from __future__ import annotations

import asyncio
from typing import Any, BinaryIO

from .cache import CACHEABLE_METHODS, WrapperCache
from .process import ProcessManager
from .protocol import JsonMessage, read_async, read_message, write_json_line, write_json_line_async


class LazyMcpProxy:
    def __init__(self, cache: WrapperCache, process: ProcessManager) -> None:
        self.cache = cache
        self.process = process
        self.initialize_params: dict[str, Any] | None = None
        self.child_initialize_sent_pid: int | None = None
        self.child_initialized_pid: int | None = None
        self._request_by_id: dict[Any, str] = {}

    async def run(self, stdin: BinaryIO, stdout: BinaryIO) -> None:
        try:
            while True:
                message = await asyncio.to_thread(read_message, stdin)
                if message is None:
                    break
                self.process.log_traffic("client->wrapper", message)
                response = await self.handle_client_message(message)
                if response is not None:
                    self.process.log_traffic("wrapper->client", response)
                    await asyncio.to_thread(write_json_line, stdout, response)
        finally:
            await self.process.stop()

    async def handle_client_message(self, message: JsonMessage) -> JsonMessage | None:
        method = message.get("method")
        request_id = message.get("id")
        if method == "initialize":
            params = message.get("params")
            self.initialize_params = params if isinstance(params, dict) else {}

        if method is None:
            self.process.log("ignored client JSON-RPC response with no matching child request")
            return None

        if isinstance(method, str) and method in CACHEABLE_METHODS and self.cache.has_response(method):
            if request_id is None:
                return None
            self.process.log(f"served cached {method}")
            response = self.cache.get_response(method, request_id)
            if response is not None:
                self.process.log_traffic("cache->wrapper", response)
            return response

        if isinstance(method, str) and method in CACHEABLE_METHODS:
            with self.cache.lock():
                if self.cache.has_response(method):
                    if request_id is None:
                        return None
                    self.process.log(f"served cached {method} after lock")
                    response = self.cache.get_response(method, request_id)
                    if response is not None:
                        self.process.log_traffic("cache->wrapper", response)
                    return response
                return await self._proxy_to_child(message)

        if method == "notifications/initialized" and not self.process.process:
            return None

        return await self._proxy_to_child(message)

    async def _proxy_to_child(self, message: JsonMessage) -> JsonMessage | None:
        try:
            child = await self.process.ensure_started()
            method = message.get("method")
            if method not in {"initialize", "notifications/initialized"}:
                await self._ensure_child_initialized(child)
            response = await self._send_and_wait(child, message)
            if method == "initialize" and response and "result" in response:
                self.child_initialize_sent_pid = child.pid
            if method == "notifications/initialized":
                self.child_initialized_pid = child.pid
                await self._refresh_discovery(child)
            self.process.touch()
            return response
        except Exception as exc:
            self.process.log(f"wrapped command error: {exc}")
            request_id = message.get("id")
            if request_id is None:
                return None
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32000, "message": f"Wrapped MCP command failed: {exc}"},
            }

    async def _ensure_child_initialized(self, child: asyncio.subprocess.Process) -> None:
        if self.child_initialized_pid == child.pid:
            return
        if not self.cache.has_result("initialize") and self.initialize_params is None:
            return

        if self.child_initialize_sent_pid != child.pid:
            init_message = {
                "jsonrpc": "2.0",
                "id": "__cua_mcp_lazy_initialize__",
                "method": "initialize",
                "params": self.initialize_params or {},
            }
            response = await self._send_and_wait(child, init_message)
            if response and "result" in response:
                self.child_initialize_sent_pid = child.pid
                self.cache.remember_result("initialize", response["result"])
        notify = {"jsonrpc": "2.0", "method": "notifications/initialized"}
        assert child.stdin is not None
        await write_json_line_async(child.stdin, notify)
        self.child_initialized_pid = child.pid
        await self._refresh_discovery(child)

    async def _refresh_discovery(self, child: asyncio.subprocess.Process) -> None:
        for method in sorted(CACHEABLE_METHODS - {"initialize"}):
            message = {"jsonrpc": "2.0", "id": f"__cua_mcp_lazy_{method}__", "method": method}
            response = await self._send_and_wait(child, message)
            if response and "result" in response:
                self.cache.remember_result(method, response["result"])

    async def _send_and_wait(
        self,
        child: asyncio.subprocess.Process,
        message: JsonMessage,
    ) -> JsonMessage | None:
        assert child.stdin is not None
        assert child.stdout is not None
        request_id = message.get("id")
        method = message.get("method")
        if request_id is not None and isinstance(method, str):
            self._request_by_id[request_id] = method

        self.process.log_traffic("wrapper->child", message)
        await write_json_line_async(child.stdin, message)
        if request_id is None:
            return None

        while True:
            response = await read_async(child.stdout)
            if response is None:
                raise RuntimeError("wrapped MCP command exited")
            self.process.log_traffic("child->wrapper", response)
            response_id = response.get("id")
            if response_id in self._request_by_id:
                response_method = self._request_by_id.pop(response_id)
                self.cache.remember_response(response_method, response)
            if response_id == request_id:
                return response
