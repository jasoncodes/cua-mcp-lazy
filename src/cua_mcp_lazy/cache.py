from __future__ import annotations

import hashlib
import fcntl
import json
import shlex
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Any


CACHEABLE_METHODS = {
    "initialize",
    "tools/list",
    "prompts/list",
    "resources/list",
    "resources/templates/list",
}


def command_hash(command: list[str], host_alias: str | None = None) -> str:
    identity = [host_alias, *command] if host_alias is not None else command
    encoded = "\0".join(identity).encode("utf-8", errors="surrogateescape")
    return hashlib.sha256(encoded).hexdigest()[:24]


@dataclass
class WrapperCache:
    command: list[str]
    path: Path
    log_path: Path
    data: dict[str, Any]

    @classmethod
    def for_command(
        cls,
        command: list[str],
        base_dir: Path | None = None,
        host_alias: str | None = None,
    ) -> "WrapperCache":
        base = base_dir or Path("~/.cache/cua-mcp-lazy").expanduser()
        base.mkdir(parents=True, exist_ok=True)
        key = command_hash(command, host_alias=host_alias)
        path = base / f"{key}.json"
        log_path = base / f"{key}.log"
        data = cls._load_data(path, command, host_alias=host_alias)
        return cls(command=command, path=path, log_path=log_path, data=data)

    @classmethod
    def _load_data(cls, path: Path, command: list[str], host_alias: str | None = None) -> dict[str, Any]:
        data: dict[str, Any] = {
            "version": 2 if host_alias is not None else 1,
            "command": command,
            "command_display": shlex.join(command),
            "responses": {},
        }
        if path.exists():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if loaded.get("command") == command and isinstance(loaded.get("responses"), dict):
                    data = loaded
            except (OSError, json.JSONDecodeError):
                pass
        return data

    def reload(self) -> None:
        self.data = self._load_data(self.path, self.command)

    @contextmanager
    def lock(self) -> Any:
        lock_path = self.path.with_suffix(".lock")
        with CacheLock(lock_path):
            self.reload()
            yield
            self.reload()

    def get_result(self, method: str) -> Any | None:
        entry = self.data.get("responses", {}).get(method)
        if not isinstance(entry, dict) or "result" not in entry:
            return None
        return entry["result"]

    def get_response(self, method: str, request_id: Any) -> dict[str, Any] | None:
        entry = self.data.get("responses", {}).get(method)
        if not isinstance(entry, dict):
            return None
        if "result" in entry:
            return {"jsonrpc": "2.0", "id": request_id, "result": entry["result"]}
        if "error" in entry:
            return {"jsonrpc": "2.0", "id": request_id, "error": entry["error"]}
        return None

    def has_result(self, method: str) -> bool:
        entry = self.data.get("responses", {}).get(method)
        return isinstance(entry, dict) and "result" in entry

    def has_response(self, method: str) -> bool:
        entry = self.data.get("responses", {}).get(method)
        return isinstance(entry, dict) and ("result" in entry or "error" in entry)

    def remember_result(self, method: str, result: Any) -> None:
        self.remember_response(method, {"jsonrpc": "2.0", "id": None, "result": result})

    def remember_response(self, method: str, response: dict[str, Any]) -> None:
        if method not in CACHEABLE_METHODS:
            return
        if "result" in response:
            entry = {"result": response["result"]}
        elif "error" in response:
            entry = {"error": response["error"]}
        else:
            return
        self.data.setdefault("responses", {})[method] = entry
        self.save()

    def save(self) -> None:
        tmp_path = self.path.with_suffix(".tmp")
        tmp_path.write_text(json.dumps(self.data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        tmp_path.replace(self.path)


class CacheLock:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._handle: Any | None = None

    def __enter__(self) -> "CacheLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._handle = self.path.open("a+", encoding="utf-8")
        fcntl.flock(self._handle.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        assert self._handle is not None
        fcntl.flock(self._handle.fileno(), fcntl.LOCK_UN)
        self._handle.close()
