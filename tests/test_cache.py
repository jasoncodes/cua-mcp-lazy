from __future__ import annotations

from cua_mcp_lazy.cache import WrapperCache, command_hash


def test_command_hash_is_stable_and_argument_sensitive() -> None:
    assert command_hash(["ssh", "host", "cmd"]) == command_hash(["ssh", "host", "cmd"])
    assert command_hash(["ssh", "host", "cmd"]) != command_hash(["ssh", "host", "cmd", "mcp"])


def test_cache_round_trip(tmp_path) -> None:
    cache = WrapperCache.for_command(["fake", "mcp"], tmp_path)
    cache.remember_result("tools/list", {"tools": [{"name": "one"}]})

    loaded = WrapperCache.for_command(["fake", "mcp"], tmp_path)

    assert loaded.get_result("tools/list") == {"tools": [{"name": "one"}]}
    assert loaded.has_result("tools/list")
