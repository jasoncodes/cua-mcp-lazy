from __future__ import annotations

from cua_mcp_lazy.cache import WrapperCache, command_hash


def test_command_hash_is_stable_and_argument_sensitive() -> None:
    assert command_hash(["ssh", "host", "cmd"]) == command_hash(["ssh", "host", "cmd"])
    assert command_hash(["ssh", "host", "cmd"]) != command_hash(["ssh", "host", "cmd", "mcp"])
    assert command_hash(["ssh", "host", "cmd"], host_alias="a") != command_hash(
        ["ssh", "host", "cmd"], host_alias="b"
    )


def test_cache_round_trip(tmp_path) -> None:
    cache = WrapperCache.for_command(["fake", "mcp"], tmp_path, host_alias="test32")
    cache.remember_result("tools/list", {"tools": [{"name": "one"}]})

    loaded = WrapperCache.for_command(["fake", "mcp"], tmp_path, host_alias="test32")

    assert loaded.get_result("tools/list") == {"tools": [{"name": "one"}]}
    assert loaded.has_result("tools/list")


def test_host_alias_keeps_same_command_caches_separate(tmp_path) -> None:
    first = WrapperCache.for_command(["fake", "mcp"], tmp_path, host_alias="test32")
    second = WrapperCache.for_command(["fake", "mcp"], tmp_path, host_alias="test64")

    first.remember_result("tools/list", {"tools": [{"name": "one"}]})

    assert not second.has_result("tools/list")
