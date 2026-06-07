# cua-mcp-lazy

`cua-mcp-lazy` is a lazy-loading MCP proxy for Cua Driver. It keeps memory and
CPU usage to a minimum when the Cua Driver MCP server is not actively being
used. It lets Codex discover cached Cua Driver tools without starting Cua
Driver during startup, which can be slow, expensive, or unreliable when it is
running against a remote host over SSH. The real Cua Driver MCP server is
launched only for live, non-discovery tool calls, then stopped after an idle
timeout.

It was written to automate a Windows VM from Mac Codex, but it should work
anywhere a Cua Driver MCP server works as long as Python is available.

## Install Or Update

Install the wrapper from your local checkout with `uv tool install`:

```bash
uv tool install /path/to/cua-mcp-lazy
```

To update an existing local install after pulling or editing this checkout, force
the tool install again:

```bash
uv tool install --force /path/to/cua-mcp-lazy
```

For development, use an editable install so changes in the checkout are reflected
without reinstalling:

```bash
uv tool install --force --editable /path/to/cua-mcp-lazy
```

Restart Codex after installing or updating the wrapper so the configured MCP
server command is relaunched with the new code.

## Example Codex Config

Use dummy or local values in committed docs. Replace these on your own machine.

```toml
[mcp_servers.cua-driver]
command = "cua-mcp-lazy"
args = [
  "ssh",
  "example-windows-host",
  "/c/Users/Example/AppData/Local/Programs/Cua/cua-driver/bin/cua-driver.exe",
  "mcp"
]
startup_timeout_sec = 120
enabled = true
```

The direct Cua Driver MCP server entry should be replaced by the proxy entry so
Codex does not open SSH directly.

## Cache And Logs

Cache files are keyed by a SHA-256 hash of the wrapped command:

```text
~/.cache/cua-mcp-lazy/<command-hash>.json
~/.cache/cua-mcp-lazy/<command-hash>.log
```

The wrapper serves successful cached responses for stable discovery methods
such as `initialize`, `tools/list`, `prompts/list`, and `resources/list`.

Traffic logging is off by default. To debug the wrapper boundary, enable it
with either `--debug-traffic` before the wrapped command or the
`CUA_MCP_LAZY_DEBUG_TRAFFIC=1` environment variable. Debug entries are appended
to the same per-command log file with directions such as `client->wrapper`,
`wrapper->child`, `child->wrapper`, and `wrapper->client`.

```toml
[mcp_servers.cua-driver.env]
CUA_MCP_LAZY_DEBUG_TRAFFIC = "1"
```

## Development

```bash
uv sync --extra test
uv run --extra test pytest
```

The wrapper itself uses only the Python standard library; test dependencies are
declared under the `test` extra.
