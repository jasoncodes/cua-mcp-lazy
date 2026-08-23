from __future__ import annotations

import pytest

from cua_mcp_lazy.config import ConfigError, DEFAULT_CONFIG_PATH, load_config


def test_config_loads_hosts_and_derives_update_command(tmp_path) -> None:
    path = tmp_path / "config.toml"
    path.write_text(
        """[settings]
idle_timeout = 12
debug_traffic = true
cache_dir = "cache"

[hosts.test32]
command = ["ssh", "test32", "cua-driver", "mcp"]

[hosts.test64]
command = ["ssh", "test64", "cua-driver", "mcp", "--socket", "pipe"]
update_command = ["ssh", "test64", "cua-driver", "update"]
""",
        encoding="utf-8",
    )

    config = load_config(path)

    assert config.settings.idle_timeout == 12
    assert config.settings.debug_traffic is True
    assert config.hosts[0].update_command == ["ssh", "test32", "cua-driver", "update"]
    assert config.hosts[1].update_command == ["ssh", "test64", "cua-driver", "update"]


def test_missing_config_has_setup_guidance(tmp_path) -> None:
    with pytest.raises(ConfigError, match="configuration file not found"):
        load_config(tmp_path / "missing.toml")


def test_default_config_path_is_user_config_path() -> None:
    assert str(DEFAULT_CONFIG_PATH).endswith(".config/cua-mcp-lazy/config.toml")


@pytest.mark.parametrize(
    "body",
    [
        "[hosts.one]\ncommand = \"not-an-array\"\n",
        "[hosts.one]\ncommand = [\"cua-driver\", \"serve\"]\n[hosts.two]\ncommand = []\n",
        "[hosts.list_hosts]\ncommand = [\"cua-driver\", \"mcp\"]\n",
    ],
)
def test_invalid_host_configuration_is_rejected(tmp_path, body: str) -> None:
    path = tmp_path / "config.toml"
    path.write_text(body, encoding="utf-8")

    with pytest.raises(ConfigError):
        load_config(path)
