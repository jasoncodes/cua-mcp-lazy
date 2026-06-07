from __future__ import annotations

import argparse
import asyncio
import os
import sys

from .cache import WrapperCache
from .process import ProcessManager
from .proxy import LazyMcpProxy


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cua-mcp-lazy",
        description="Lazy-loading MCP proxy that starts Cua Driver on demand.",
    )
    parser.add_argument(
        "--idle-timeout",
        type=float,
        default=60.0,
        help="Seconds to keep the wrapped MCP process alive after live activity.",
    )
    parser.add_argument(
        "--debug-traffic",
        action="store_true",
        help="Log JSON-RPC traffic directions to the per-command log file.",
    )
    parser.add_argument(
        "command",
        nargs=argparse.REMAINDER,
        help="Wrapped MCP command and arguments.",
    )
    return parser


async def amain(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.error("wrapped MCP command is required")

    cache = WrapperCache.for_command(args.command)
    debug_traffic = args.debug_traffic or os.environ.get("CUA_MCP_LAZY_DEBUG_TRAFFIC") in {"1", "true", "yes", "on"}
    process = ProcessManager(
        args.command,
        cache.log_path,
        idle_timeout=args.idle_timeout,
        debug_traffic=debug_traffic,
    )
    proxy = LazyMcpProxy(cache, process)
    await proxy.run(sys.stdin.buffer, sys.stdout.buffer)
    return 0


def main(argv: list[str] | None = None) -> int:
    return asyncio.run(amain(argv))


if __name__ == "__main__":
    raise SystemExit(main())
