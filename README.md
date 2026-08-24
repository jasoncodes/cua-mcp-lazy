# cua-mcp-lazy

`cua-mcp-lazy` is a lazy-loading, multi-host MCP proxy for Cua Driver. It lets
one MCP registration expose a compact Cua tool interface with a required
`host` argument. Each configured host has its own process, cache, log, and
update lifecycle. Cua Driver is launched only when discovery or a live call
needs it, then stopped after an idle timeout.

It was written to automate a Windows VM from Mac Codex, but it should work
anywhere a Cua Driver MCP server works as long as Python is available.

## Install Or Update

Install the wrapper from your local checkout with `uv tool install`:

```bash
cd /path/to/cua-mcp-lazy
uv tool install .
```

To update an existing local install after pulling or editing this checkout, force
the tool install again:

```bash
cd /path/to/cua-mcp-lazy
uv tool install --force .
```

For development, use an editable install so changes in the checkout are reflected
without reinstalling:

```bash
cd /path/to/cua-mcp-lazy
uv tool install --force --editable .
```

Restart Codex after installing or updating the wrapper so the configured MCP
server command is relaunched with the new code.

## Configuration

The wrapper loads `~/.config/cua-mcp-lazy/config.toml` by default. Use
`--config PATH` to select another file. Commands are explicit TOML argv arrays;
there is no shell interpolation or arbitrary runtime host selection.

If a host command ends with exactly `mcp`, its update command is derived by
replacing that final argument with `update`. Otherwise, provide
`update_command` explicitly. The update command is the base `cua-driver update`
command; the wrapper adds `--json` for checks and `--apply --json` for updates.

```toml
[settings]
idle_timeout = 60
debug_traffic = false
cache_dir = "~/.cache/cua-mcp-lazy"

[hosts.test32]
command = [
  "ssh",
  "example-windows-host",
  "/c/Users/Example/AppData/Local/Programs/Cua/cua-driver/bin/cua-driver.exe",
  "mcp",
]

[hosts.test64]
command = [
  "ssh",
  "another-windows-host",
  "/c/Users/Example/AppData/Local/Programs/Cua/cua-driver/bin/cua-driver.exe",
  "mcp",
]
```

Register the wrapper with Codex:

```toml
[mcp_servers.cua-driver]
command = "cua-mcp-lazy"
args = ["--config", "/Users/Example/.config/cua-mcp-lazy/config.toml"]
startup_timeout_sec = 120
enabled = true
```

The direct Cua Driver MCP server entry should be replaced by the proxy entry so
Codex does not open SSH directly.

## MCP Interface

The proxy adds a required `host` property to each Cua tool. The value is an
enum of configured aliases, so the model cannot select an arbitrary hostname.

It also exposes these wrapper-owned tools:

- `list_hosts` reports configured aliases, detected driver versions, active
  session state, schema compatibility, update availability, and errors. An
  `active: false` host can still be used; its session starts on demand.
- `check_host_update(host)` checks for an update without installing it.
- `update_host(host)` stops the selected child, applies the update, and
  rediscovers the host. Calls for that host are rejected while it is updating.

Cold discovery probes up to eight hosts concurrently with a 30-second overall
deadline. The canonical schema is selected from the highest valid dotted-number
driver version, with deterministic TOML-order tie-breaking. Schema wording may
differ, but input schemas must be compatible; incompatibilities are reported by
`list_hosts` and do not quarantine the host.

## Cache And Logs

Each host cache is keyed by a SHA-256 hash of the NUL-joined host alias followed
by its exact command arguments:

```text
~/.cache/cua-mcp-lazy/<host-command-hash>.json
~/.cache/cua-mcp-lazy/<host-command-hash>.log
```

Raw per-host responses are cached for stable discovery methods such as
`initialize`, `tools/list`, `prompts/list`, and `resources/list`. The aggregate
host-aware schema is derived in memory and is not persisted separately. Existing
single-host cache files are left untouched by the multi-host format.

Traffic logging is off by default. Set `debug_traffic = true` in `[settings]`
to log JSON-RPC directions. Debug entries are appended to the host log with
directions such as `client->wrapper`,
`wrapper->child`, `child->wrapper`, and `wrapper->client`.

## Development

```bash
uv sync --extra test
uv run --extra test pytest
```

The wrapper itself uses only the Python standard library; test dependencies are
declared under the `test` extra.
