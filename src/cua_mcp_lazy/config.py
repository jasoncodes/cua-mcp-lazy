from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any


DEFAULT_CONFIG_PATH = Path("~/.config/cua-mcp-lazy/config.toml").expanduser()


class ConfigError(ValueError):
    """Raised when the wrapper configuration is missing or invalid."""


@dataclass(frozen=True)
class HostConfig:
    alias: str
    command: list[str]
    update_command: list[str] | None


@dataclass(frozen=True)
class Settings:
    idle_timeout: float = 60.0
    debug_traffic: bool = False
    cache_dir: Path = Path("~/.cache/cua-mcp-lazy")


@dataclass(frozen=True)
class AppConfig:
    path: Path
    settings: Settings
    hosts: list[HostConfig]


def load_config(path: Path | None = None) -> AppConfig:
    config_path = (path or DEFAULT_CONFIG_PATH).expanduser()
    if not config_path.is_file():
        raise ConfigError(
            f"configuration file not found: {config_path}\n"
            "Create it with at least one [hosts.<alias>] command, or pass --config PATH."
        )
    try:
        with config_path.open("rb") as handle:
            raw = tomllib.load(handle)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML in {config_path}: {exc}") from exc
    except OSError as exc:
        raise ConfigError(f"could not read {config_path}: {exc}") from exc

    settings = _parse_settings(raw.get("settings", {}), config_path)
    raw_hosts = raw.get("hosts")
    if not isinstance(raw_hosts, dict) or not raw_hosts:
        raise ConfigError(f"{config_path} must define at least one [hosts.<alias>] table")

    hosts: list[HostConfig] = []
    for alias, value in raw_hosts.items():
        if not isinstance(alias, str) or not alias:
            raise ConfigError(f"{config_path} contains an invalid host alias")
        if alias in {"list_hosts", "check_host_update", "update_host"}:
            raise ConfigError(f"host alias {alias!r} is reserved by the wrapper")
        if not isinstance(value, dict):
            raise ConfigError(f"[hosts.{alias}] must be a TOML table")
        command = _argv(value.get("command"), f"[hosts.{alias}].command")
        update_value = value.get("update_command")
        if update_value is None and command[-1] == "mcp":
            update_command = [*command[:-1], "update"]
        elif update_value is None:
            update_command = None
        else:
            update_command = _argv(update_value, f"[hosts.{alias}].update_command")
        hosts.append(HostConfig(alias=alias, command=command, update_command=update_command))

    return AppConfig(path=config_path, settings=settings, hosts=hosts)


def _parse_settings(value: Any, config_path: Path) -> Settings:
    if not isinstance(value, dict):
        raise ConfigError(f"[settings] in {config_path} must be a TOML table")
    idle_timeout = value.get("idle_timeout", 60.0)
    if not isinstance(idle_timeout, (int, float)) or isinstance(idle_timeout, bool) or idle_timeout <= 0:
        raise ConfigError("settings.idle_timeout must be a positive number")
    debug_traffic = value.get("debug_traffic", False)
    if not isinstance(debug_traffic, bool):
        raise ConfigError("settings.debug_traffic must be true or false")
    cache_dir_value = value.get("cache_dir", "~/.cache/cua-mcp-lazy")
    if not isinstance(cache_dir_value, str) or not cache_dir_value:
        raise ConfigError("settings.cache_dir must be a non-empty string")
    return Settings(
        idle_timeout=float(idle_timeout),
        debug_traffic=debug_traffic,
        cache_dir=Path(cache_dir_value).expanduser(),
    )


def _argv(value: Any, name: str) -> list[str]:
    if not isinstance(value, list) or not value or not all(isinstance(item, str) for item in value):
        raise ConfigError(f"{name} must be a non-empty TOML array of strings")
    return list(value)
