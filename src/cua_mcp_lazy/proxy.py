from __future__ import annotations

import asyncio
import copy
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO

from .cache import CACHEABLE_METHODS, WrapperCache
from .config import AppConfig, HostConfig
from .process import ProcessManager, run_command
from .protocol import JsonMessage, read_async, read_message, write_json_line, write_json_line_async


DISCOVERY_TIMEOUT = 30.0
DISCOVERY_CONCURRENCY = 8
WRAPPER_TOOLS = {"list_hosts", "check_host_update", "update_host"}
DISCOVERY_METHODS = sorted(CACHEABLE_METHODS - {"initialize"})


@dataclass
class HostRuntime:
    config: HostConfig
    cache: WrapperCache
    process: ProcessManager
    version: str | None = None
    last_error: str | None = None
    schema_compatible: bool | None = None
    schema_issue: str | None = None
    update_available: bool | None = None
    stale_after_update: bool = False
    child_initialized_pid: int | None = None
    update_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    _request_by_id: dict[Any, str] = field(default_factory=dict)

    async def discover(self, initialize_params: dict[str, Any]) -> bool:
        try:
            child = await self.process.ensure_started()
            if self.child_initialized_pid != child.pid:
                request = {
                    "jsonrpc": "2.0",
                    "id": f"__cua_mcp_lazy_{self.config.alias}_initialize__",
                    "method": "initialize",
                    "params": initialize_params,
                }
                response = await self._send_and_wait(child, request, "initialize")
                if not response or "result" not in response:
                    raise RuntimeError(_response_error(response, "initialize failed"))
                self.child_initialized_pid = child.pid
                notify = {"jsonrpc": "2.0", "method": "notifications/initialized"}
                assert child.stdin is not None
                await write_json_line_async(child.stdin, notify)

            tools_list_succeeded = False
            discovery_error: str | None = None
            for method in DISCOVERY_METHODS:
                if method == "tools/list":
                    response = await self._discover_tools_list(child)
                else:
                    request = {
                        "jsonrpc": "2.0",
                        "id": f"__cua_mcp_lazy_{self.config.alias}_{method}__",
                        "method": method,
                    }
                    response = await self._send_and_wait(child, request, method)
                if response and "error" in response:
                    if method == "tools/list":
                        discovery_error = _response_error(response, "tools/list failed")
                    continue
                if method == "tools/list" and response and "result" in response:
                    tools_list_succeeded = True
            if not tools_list_succeeded:
                self.last_error = discovery_error or "tools/list did not return a result"
                return False
            self.version = _server_version(self.cache.get_result("initialize"))
            self.last_error = None
            self.stale_after_update = False
            self.process.touch()
            return self.cache.has_result("tools/list")
        except Exception as exc:
            self.last_error = str(exc)
            self.process.log(f"host {self.config.alias} discovery error: {exc}")
            return False

    async def _discover_tools_list(self, child: asyncio.subprocess.Process) -> JsonMessage | None:
        cursor: str | None = None
        seen_cursors: set[str] = set()
        pages: list[dict[str, Any]] = []

        while True:
            page = len(pages)
            request_id = f"__cua_mcp_lazy_{self.config.alias}_tools_list_{page}__"
            request: JsonMessage = {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": "tools/list",
            }
            if cursor is not None:
                request["params"] = {"cursor": cursor}
            response = await self._send_and_wait(child, request)
            if response is None or "error" in response:
                if response is not None:
                    self.cache.remember_response("tools/list", response)
                return response

            result = response.get("result")
            if not isinstance(result, dict):
                self.cache.remember_response("tools/list", response)
                return response
            pages.append(result)

            next_cursor = result.get("nextCursor")
            if next_cursor is None:
                aggregated = _aggregate_tool_pages(pages)
                self.cache.remember_result("tools/list", aggregated)
                return {"jsonrpc": "2.0", "id": response.get("id"), "result": aggregated}
            if not isinstance(next_cursor, str):
                return self._tools_list_discovery_error(
                    response.get("id"), "tools/list returned a non-string nextCursor"
                )
            if next_cursor in seen_cursors:
                return self._tools_list_discovery_error(
                    response.get("id"), "tools/list returned a repeating nextCursor"
                )
            seen_cursors.add(next_cursor)
            cursor = next_cursor

    def _tools_list_discovery_error(self, request_id: Any, message: str) -> JsonMessage:
        response: JsonMessage = {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": -32603, "message": message},
        }
        self.cache.remember_response("tools/list", response)
        return response

    async def call(self, message: JsonMessage, initialize_params: dict[str, Any]) -> JsonMessage | None:
        if self.child_initialized_pid is None or not self.process.process or self.process.process.returncode is not None:
            if not await self.discover(initialize_params):
                raise RuntimeError(self.last_error or "host discovery failed")
        child = await self.process.ensure_started()
        response = await self._send_and_wait(child, message)
        self.process.touch()
        return response

    async def stop(self) -> None:
        await self.process.stop()
        self.child_initialized_pid = None

    async def _send_and_wait(
        self,
        child: asyncio.subprocess.Process,
        message: JsonMessage,
        cache_method: str | None = None,
    ) -> JsonMessage | None:
        assert child.stdin is not None
        assert child.stdout is not None
        request_id = message.get("id")
        if request_id is not None and cache_method:
            self._request_by_id[request_id] = cache_method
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
            response_method = self._request_by_id.pop(response_id, None)
            if response_method:
                self.cache.remember_response(response_method, response)
            if response_id == request_id:
                return response


class LazyMcpProxy:
    def __init__(self, config: AppConfig, hosts: list[HostRuntime]) -> None:
        self.config = config
        self.hosts = hosts
        self.host_by_alias = {host.config.alias: host for host in hosts}
        self.initialize_params: dict[str, Any] = {}
        self.client_initialized = False
        self._discovery_task: asyncio.Task[None] | None = None
        self._notifications: list[JsonMessage] = []
        self._schema_signature: str | None = None
        self._canonical_alias: str | None = None
        self._schema_issues: dict[str, str] = {}
        self._cleanup_tasks: set[asyncio.Task[None]] = set()

    @classmethod
    def from_config(cls, config: AppConfig) -> "LazyMcpProxy":
        hosts = []
        for host_config in config.hosts:
            cache = WrapperCache.for_command(
                host_config.command,
                base_dir=config.settings.cache_dir,
                host_alias=host_config.alias,
            )
            process = ProcessManager(
                host_config.command,
                cache.log_path,
                idle_timeout=config.settings.idle_timeout,
                debug_traffic=config.settings.debug_traffic,
            )
            hosts.append(HostRuntime(host_config, cache, process))
        return cls(config, hosts)

    async def run(self, stdin: BinaryIO, stdout: BinaryIO) -> None:
        try:
            while True:
                message = await asyncio.to_thread(read_message, stdin)
                if message is None:
                    break
                self._log_traffic("client->wrapper", message)
                response = await self.handle_client_message(message)
                if response is not None:
                    self._log_traffic("wrapper->client", response)
                    await asyncio.to_thread(write_json_line, stdout, response)
                for notification in self._take_notifications():
                    self._log_traffic("wrapper->client", notification)
                    await asyncio.to_thread(write_json_line, stdout, notification)
        finally:
            cleanup_tasks = list(self._cleanup_tasks)
            if cleanup_tasks:
                await asyncio.gather(*cleanup_tasks, return_exceptions=True)
            await asyncio.gather(*(host.stop() for host in self.hosts))

    async def handle_client_message(self, message: JsonMessage) -> JsonMessage | None:
        method = message.get("method")
        request_id = message.get("id")
        if method == "initialize":
            params = message.get("params")
            self.initialize_params = params if isinstance(params, dict) else {}
            await self._ensure_schema()
            self.client_initialized = True
            return self._initialize_response(request_id)
        if method is None:
            self._log("ignored client JSON-RPC response with no matching child request")
            return None
        if method == "notifications/initialized":
            return None
        if method == "tools/list":
            await self._ensure_schema()
            return self._response(request_id, {"tools": self._tools_list()})
        if method in {"prompts/list", "resources/list", "resources/templates/list"}:
            await self._ensure_schema()
            result = self._canonical_result(method)
            if result is None:
                return self._tool_error_response(request_id, f"No host has a usable {method} response")
            return self._response(request_id, result)
        if method == "tools/call":
            return await self._handle_tool_call(message)
        return self._tool_error_response(request_id, f"Unsupported MCP method: {method}")

    async def _ensure_schema(self) -> None:
        self._recompute_compatibility()
        if self._canonical_runtime() is not None:
            return
        if self._discovery_task is None:
            self._discovery_task = asyncio.create_task(self._discover_all())
        task = self._discovery_task
        try:
            await task
        finally:
            self._recompute_compatibility()
            if self._discovery_task is task and self._canonical_runtime() is None:
                self._discovery_task = None

    async def _discover_all(self) -> None:
        semaphore = asyncio.Semaphore(DISCOVERY_CONCURRENCY)

        async def probe(host: HostRuntime) -> None:
            async with semaphore:
                try:
                    await asyncio.wait_for(host.discover(self.initialize_params), timeout=DISCOVERY_TIMEOUT)
                except asyncio.TimeoutError:
                    host.last_error = f"discovery timed out after {DISCOVERY_TIMEOUT:g}s"
                    self._schedule_stop(host)

        tasks = [asyncio.create_task(probe(host)) for host in self.hosts]
        try:
            await asyncio.wait_for(asyncio.gather(*tasks), timeout=DISCOVERY_TIMEOUT)
        except asyncio.TimeoutError:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            for host in self.hosts:
                if host.process.process and host.process.process.returncode is None:
                    host.last_error = f"discovery timed out after {DISCOVERY_TIMEOUT:g}s"
                    self._schedule_stop(host)

    async def _handle_tool_call(self, message: JsonMessage) -> JsonMessage | None:
        request_id = message.get("id")
        params = message.get("params")
        if not isinstance(params, dict) or not isinstance(params.get("name"), str):
            return self._tool_error_response(request_id, "tools/call requires params.name")
        name = params["name"]
        arguments = params.get("arguments", {})
        if not isinstance(arguments, dict):
            return self._tool_error_response(request_id, "tool arguments must be an object")
        if name == "list_hosts":
            return self._response(request_id, self._list_hosts_result())
        if name in {"check_host_update", "update_host"}:
            host_alias = arguments.get("host")
            host = self._get_host(host_alias)
            if host is None:
                return self._tool_error_response(request_id, self._host_error(host_alias))
            if name == "check_host_update":
                return await self._check_update(request_id, host)
            return await self._apply_update(request_id, host)

        host_alias = arguments.get("host")
        host = self._get_host(host_alias)
        if host is None:
            return self._tool_error_response(request_id, self._host_error(host_alias))
        if name in WRAPPER_TOOLS:
            return self._tool_error_response(request_id, f"wrapper tool {name!r} is not callable this way")
        forwarded = copy.deepcopy(message)
        forwarded_params = dict(params)
        forwarded_args = dict(arguments)
        del forwarded_args["host"]
        forwarded_params["arguments"] = forwarded_args
        forwarded["params"] = forwarded_params
        try:
            response = await host.call(forwarded, self.initialize_params)
            self._recompute_compatibility()
            return response
        except Exception as exc:
            host.last_error = str(exc)
            return self._tool_error_response(request_id, f"Host {host.config.alias!r} failed: {exc}")

    async def _check_update(self, request_id: Any, host: HostRuntime) -> JsonMessage:
        if host.config.update_command is None:
            return self._tool_error_response(request_id, f"Host {host.config.alias!r} has no update command configured")
        async with host.update_lock:
            try:
                result = await self._run_maintenance(host, apply=False)
                host.update_available = result.get("update_available") if isinstance(result.get("update_available"), bool) else None
                host.last_error = None
                return self._response(request_id, self._tool_result(result))
            except Exception as exc:
                host.last_error = str(exc)
                return self._tool_error_response(request_id, f"Update check failed for {host.config.alias!r}: {exc}")

    async def _apply_update(self, request_id: Any, host: HostRuntime) -> JsonMessage:
        if host.config.update_command is None:
            return self._tool_error_response(request_id, f"Host {host.config.alias!r} has no update command configured")
        async with host.update_lock:
            await host.stop()
            try:
                result = await self._run_maintenance(host, apply=True)
            except Exception as exc:
                host.last_error = str(exc)
                return self._tool_error_response(request_id, f"Update failed for {host.config.alias!r}: {exc}")

            host.stale_after_update = True
            discovered = await self._discover_one(host)
            if not discovered:
                return self._tool_error_response(
                    request_id,
                    f"Update installed for {host.config.alias!r}, but post-update discovery failed: "
                    f"{host.last_error or 'unknown error'}",
                )
            self._recompute_compatibility()
            host.update_available = False
            return self._response(request_id, self._tool_result(result, message="Update installed and verified"))

    async def _discover_one(self, host: HostRuntime) -> bool:
        try:
            result = await asyncio.wait_for(host.discover(self.initialize_params), timeout=DISCOVERY_TIMEOUT)
            self._recompute_compatibility()
            return result
        except asyncio.TimeoutError:
            host.last_error = f"discovery timed out after {DISCOVERY_TIMEOUT:g}s"
            self._schedule_stop(host)
            return False

    async def _run_maintenance(self, host: HostRuntime, apply: bool) -> dict[str, Any]:
        assert host.config.update_command is not None
        command = [*host.config.update_command, "--json"]
        if apply:
            command.insert(-1, "--apply")
        host.process.log(f"running maintenance command: {command!r}")
        returncode, stdout, stderr = await run_command(command, DISCOVERY_TIMEOUT, host.cache.log_path)
        output = stdout.decode("utf-8", errors="replace").strip()
        error = stderr.decode("utf-8", errors="replace").strip()
        if returncode != 0:
            raise RuntimeError(error or output or f"command exited with status {returncode}")
        try:
            parsed = json.loads(output) if output else {}
            if not isinstance(parsed, dict):
                parsed = {"output": output}
        except json.JSONDecodeError:
            parsed = {"output": output}
        if error:
            parsed["stderr"] = error
        return parsed

    def _initialize_response(self, request_id: Any) -> JsonMessage:
        runtime = self._canonical_runtime()
        result = copy.deepcopy(runtime.cache.get_result("initialize")) if runtime else None
        if not isinstance(result, dict):
            result = {
                "protocolVersion": "2025-03-26",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "cua-mcp-lazy", "version": "0.1.0"},
            }
        capabilities = result.setdefault("capabilities", {})
        if not isinstance(capabilities, dict):
            capabilities = result["capabilities"] = {}
        tools_capability = capabilities.setdefault("tools", {})
        if not isinstance(tools_capability, dict):
            tools_capability = capabilities["tools"] = {}
        tools_capability["listChanged"] = True
        instructions = result.get("instructions")
        wrapper_instructions = (
            "This proxy exposes multiple statically configured Cua Driver hosts. "
            "Every Cua tool call requires a host alias from the host enum. "
            "Call list_hosts to inspect versions, active session state, schema compatibility, and errors. "
            "A host with active=false can still be used; its session starts on demand."
        )
        result["instructions"] = f"{instructions}\n\n{wrapper_instructions}" if instructions else wrapper_instructions
        return self._response(request_id, result)

    def _tools_list(self) -> list[dict[str, Any]]:
        tools = [self._list_hosts_definition(), self._check_update_definition(), self._apply_update_definition()]
        runtime = self._canonical_runtime()
        if runtime is None:
            return tools
        raw_tools = runtime.cache.get_result("tools/list")
        if not isinstance(raw_tools, dict) or not isinstance(raw_tools.get("tools"), list):
            return tools
        aliases = list(self.host_by_alias)
        for raw_tool in raw_tools["tools"]:
            if not isinstance(raw_tool, dict) or not isinstance(raw_tool.get("name"), str):
                continue
            name = raw_tool["name"]
            if name in WRAPPER_TOOLS:
                self._schema_issues[f"tool:{name}"] = "downstream tool collides with a wrapper-owned tool"
                continue
            patched = copy.deepcopy(raw_tool)
            try:
                patched["inputSchema"] = _patch_input_schema(patched.get("inputSchema"), aliases)
            except ValueError as exc:
                self._schema_issues[f"tool:{name}"] = str(exc)
                continue
            tools.append(patched)
        return tools

    def _list_hosts_result(self) -> dict[str, Any]:
        rows = []
        for host in self.hosts:
            active = bool(host.process.process and host.process.process.returncode is None)
            rows.append(
                {
                    "host": host.config.alias,
                    "version": host.version,
                    "active": active,
                    "schema_compatible": host.schema_compatible,
                    "schema_issue": host.schema_issue,
                    "update_available": host.update_available,
                    "error": host.last_error,
                }
            )
        return self._tool_result({"hosts": rows})

    def _canonical_result(self, method: str) -> Any | None:
        runtime = self._canonical_runtime()
        return runtime.cache.get_result(method) if runtime else None

    def _canonical_runtime(self) -> HostRuntime | None:
        candidates = [
            host
            for host in self.hosts
            if not host.stale_after_update and host.cache.has_result("tools/list")
        ]
        if not candidates:
            self._canonical_alias = None
            return None
        winner = max(candidates, key=lambda host: (_version_rank(host.version), self.hosts.index(host)))
        self._canonical_alias = winner.config.alias
        return winner

    def _recompute_compatibility(self) -> None:
        for host in self.hosts:
            host.version = _server_version(host.cache.get_result("initialize"))
            host.schema_compatible = None
            host.schema_issue = None
        canonical = self._canonical_runtime()
        if canonical is None:
            self._schema_issues = {}
            return
        canonical_tools = _tool_schema_map(canonical.cache.get_result("tools/list"))
        self._schema_issues = {}
        for host in self.hosts:
            if host is canonical:
                host.schema_compatible = True
                continue
            if not host.cache.has_result("tools/list"):
                host.schema_compatible = None
                continue
            issues = _compare_tool_schemas(canonical_tools, _tool_schema_map(host.cache.get_result("tools/list")))
            host.schema_compatible = not issues
            host.schema_issue = "; ".join(issues) if issues else None
        signature = json.dumps(self._tools_list(), sort_keys=True, separators=(",", ":"))
        if self._schema_issues:
            issue_text = "; ".join(f"{key}: {value}" for key, value in sorted(self._schema_issues.items()))
            canonical.schema_compatible = False
            canonical.schema_issue = issue_text
        if self._schema_signature is not None and signature != self._schema_signature and self.client_initialized:
            self._notifications.append({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"})
        self._schema_signature = signature

    def _get_host(self, alias: Any) -> HostRuntime | None:
        return self.host_by_alias.get(alias) if isinstance(alias, str) else None

    def _host_error(self, alias: Any) -> str:
        if alias is None:
            return f"host is required; choose one of {list(self.host_by_alias)}"
        return f"unknown host {alias!r}; choose one of {list(self.host_by_alias)}"

    def _take_notifications(self) -> list[JsonMessage]:
        notifications, self._notifications = self._notifications, []
        return notifications

    def _schedule_stop(self, host: HostRuntime) -> None:
        task = asyncio.create_task(host.stop())
        self._cleanup_tasks.add(task)
        task.add_done_callback(self._cleanup_finished)

    def _cleanup_finished(self, task: asyncio.Task[None]) -> None:
        self._cleanup_tasks.discard(task)
        if not task.cancelled():
            task.exception()

    def _log(self, message: str) -> None:
        for host in self.hosts:
            host.process.log(message)

    def _log_traffic(self, direction: str, message: JsonMessage) -> None:
        for host in self.hosts:
            host.process.log_traffic(direction, message)

    @staticmethod
    def _response(request_id: Any, result: Any) -> JsonMessage:
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    @staticmethod
    def _tool_result(value: Any, message: str | None = None) -> dict[str, Any]:
        structured = value if isinstance(value, dict) else {"value": value}
        text = message or json.dumps(value, indent=2, sort_keys=True)
        return {"content": [{"type": "text", "text": text}], "structuredContent": structured}

    @classmethod
    def _tool_error_response(cls, request_id: Any, message: str) -> JsonMessage:
        return cls._response(request_id, {"isError": True, "content": [{"type": "text", "text": message}]})

    @staticmethod
    def _list_hosts_definition() -> dict[str, Any]:
        return {
            "name": "list_hosts",
            "description": (
                "List configured Cua hosts, versions, active session state, schema compatibility, and errors. "
                "A host with active=false can still be used; its session starts on demand."
            ),
            "inputSchema": {"type": "object", "additionalProperties": False},
        }

    def _check_update_definition(self) -> dict[str, Any]:
        return _host_tool_definition("check_host_update", "Check for a Cua Driver update without installing it.", self.host_by_alias)

    def _apply_update_definition(self) -> dict[str, Any]:
        return _host_tool_definition("update_host", "Install the latest Cua Driver update for a configured host.", self.host_by_alias)


def _host_tool_definition(name: str, description: str, hosts: dict[str, HostRuntime]) -> dict[str, Any]:
    return {
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": {"host": {"type": "string", "enum": list(hosts)}},
            "required": ["host"],
            "additionalProperties": False,
        },
    }


def _patch_input_schema(schema: Any, aliases: list[str]) -> dict[str, Any]:
    if not isinstance(schema, dict) or schema.get("type") != "object":
        raise ValueError("input schema must be an object schema")
    patched = copy.deepcopy(schema)
    properties = patched.setdefault("properties", {})
    if not isinstance(properties, dict):
        raise ValueError("input schema properties must be an object")
    if "host" in properties:
        raise ValueError("downstream tool already defines reserved input property 'host'")
    properties["host"] = {"type": "string", "enum": aliases}
    required = patched.setdefault("required", [])
    if not isinstance(required, list):
        raise ValueError("input schema required must be an array")
    if "host" not in required:
        required.append("host")
    return patched


def _tool_schema_map(result: Any) -> dict[str, Any]:
    if not isinstance(result, dict) or not isinstance(result.get("tools"), list):
        return {}
    return {
        tool["name"]: _normalize_schema(tool.get("inputSchema"))
        for tool in result["tools"]
        if isinstance(tool, dict) and isinstance(tool.get("name"), str)
    }


def _aggregate_tool_pages(pages: list[dict[str, Any]]) -> dict[str, Any]:
    aggregated = copy.deepcopy(pages[0])
    tools: list[Any] = []
    for page in pages:
        page_tools = page.get("tools")
        if isinstance(page_tools, list):
            tools.extend(copy.deepcopy(page_tools))
    if any("tools" in page for page in pages):
        aggregated["tools"] = tools
    aggregated.pop("nextCursor", None)
    return aggregated


def _compare_tool_schemas(canonical: dict[str, Any], candidate: dict[str, Any]) -> list[str]:
    issues: list[str] = []
    if set(canonical) != set(candidate):
        missing = sorted(set(canonical) - set(candidate))
        extra = sorted(set(candidate) - set(canonical))
        if missing:
            issues.append(f"missing tools: {', '.join(missing)}")
        if extra:
            issues.append(f"extra tools: {', '.join(extra)}")
    for name in sorted(set(canonical) & set(candidate)):
        if _normalize_schema(canonical[name]) != _normalize_schema(candidate[name]):
            issues.append(f"input schema differs for {name}")
    return issues


def _normalize_schema(value: Any) -> Any:
    return _normalize_schema_value(value, parent_key=None)


def _normalize_schema_value(value: Any, parent_key: str | None) -> Any:
    if isinstance(value, dict):
        return {
            key: _normalize_schema_value(item, parent_key=key)
            for key, item in value.items()
            if key not in {"description", "title", "$comment"}
        }
    if isinstance(value, list):
        normalized = [_normalize_schema_value(item, parent_key=None) for item in value]
        if parent_key in {"allOf", "anyOf", "enum", "oneOf", "required", "type"}:
            return sorted(normalized, key=lambda item: json.dumps(item, sort_keys=True, separators=(",", ":")))
        return normalized
    return value


def _server_version(result: Any) -> str | None:
    if not isinstance(result, dict):
        return None
    info = result.get("serverInfo")
    version = info.get("version") if isinstance(info, dict) else None
    return version if isinstance(version, str) else None


def _version_rank(version: str | None) -> tuple[int, ...]:
    if not version:
        return (-1,)
    parts = version.split(".")
    if not parts or any(not part.isdigit() for part in parts):
        return (-1,)
    return tuple(int(part) for part in parts)


def _response_error(response: JsonMessage | None, fallback: str) -> str:
    if isinstance(response, dict) and isinstance(response.get("error"), dict):
        return str(response["error"].get("message") or fallback)
    return fallback
