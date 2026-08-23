from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from .config import ConfigError, load_config
from .proxy import LazyMcpProxy


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cua-mcp-lazy",
        description="Lazy-loading multi-host MCP proxy for Cua Driver.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        help="TOML configuration path; defaults to ~/.config/cua-mcp-lazy/config.toml.",
    )
    return parser


async def amain(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
    except ConfigError as exc:
        parser.error(str(exc))

    proxy = LazyMcpProxy.from_config(config)
    await proxy.run(sys.stdin.buffer, sys.stdout.buffer)
    return 0


def main(argv: list[str] | None = None) -> int:
    return asyncio.run(amain(argv))


if __name__ == "__main__":
    raise SystemExit(main())
