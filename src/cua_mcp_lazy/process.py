from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import json
import os
import signal
from pathlib import Path
from typing import Any, Sequence


class ProcessManager:
    def __init__(
        self,
        command: list[str],
        log_path: Path,
        idle_timeout: float = 60.0,
        debug_traffic: bool = False,
        stream_limit: int = 128 * 1024 * 1024,
    ) -> None:
        self.command = command
        self.log_path = log_path
        self.idle_timeout = idle_timeout
        self.debug_traffic = debug_traffic
        self.stream_limit = stream_limit
        self.process: asyncio.subprocess.Process | None = None
        self._idle_task: asyncio.Task[None] | None = None
        self._stop_lock = asyncio.Lock()

    async def ensure_started(self) -> asyncio.subprocess.Process:
        if self.process and self.process.returncode is None:
            return self.process

        self.log("starting wrapped MCP command")
        self.process = await asyncio.create_subprocess_exec(
            *self.command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=(os.name == "posix"),
            limit=self.stream_limit,
        )
        asyncio.create_task(self._copy_stderr(self.process))
        self.touch()
        return self.process

    def touch(self) -> None:
        if self._idle_task:
            self._idle_task.cancel()
        self._idle_task = asyncio.create_task(self._idle_shutdown())

    async def stop(self) -> None:
        async with self._stop_lock:
            current_task = asyncio.current_task()
            if self._idle_task and self._idle_task is not current_task:
                self._idle_task.cancel()
                self._idle_task = None
            proc = self.process
            if not proc or proc.returncode is not None:
                return
            self.log("stopping wrapped MCP command")
            await self._terminate_process(proc)

    async def _idle_shutdown(self) -> None:
        try:
            await asyncio.sleep(self.idle_timeout)
            await self.stop()
        except asyncio.CancelledError:
            return

    async def _terminate_process(self, proc: asyncio.subprocess.Process) -> None:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            if os.name == "posix" and proc.pid:
                os.killpg(proc.pid, signal.SIGTERM)
            else:
                proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), timeout=5)
            self.log("wrapped MCP command exited cleanly")
            return
        except asyncio.TimeoutError:
            self.log("wrapped MCP command did not exit; killing")

        with contextlib.suppress(ProcessLookupError, PermissionError):
            if os.name == "posix" and proc.pid:
                os.killpg(proc.pid, signal.SIGKILL)
            else:
                proc.kill()
        await proc.wait()

    async def _copy_stderr(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stderr is not None
        while True:
            line = await proc.stderr.readline()
            if not line:
                break
            self.log("stderr: " + line.decode("utf-8", errors="replace").rstrip())

    def log(self, message: str) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        stamp = dt.datetime.now(dt.UTC).isoformat()
        with self.log_path.open("a", encoding="utf-8") as handle:
            handle.write(f"{stamp} {message}\n")

    def log_traffic(self, direction: str, message: dict[str, Any]) -> None:
        if not self.debug_traffic:
            return
        encoded = json.dumps(message, separators=(",", ":"), sort_keys=True, default=str)
        self.log(f"traffic {direction}: {encoded}")


async def run_command(
    command: Sequence[str],
    timeout: float,
    log_path: Path,
) -> tuple[int, bytes, bytes]:
    """Run a bounded maintenance command and capture its output."""
    process = await asyncio.create_subprocess_exec(
        *command,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=(os.name == "posix"),
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            if os.name == "posix" and process.pid:
                os.killpg(process.pid, signal.SIGTERM)
            else:
                process.terminate()
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(process.wait(), timeout=5)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write(f"maintenance command timed out after {timeout:g}s: {command!r}\n")
        raise TimeoutError(f"command timed out after {timeout:g}s")
    return process.returncode or 0, stdout, stderr
