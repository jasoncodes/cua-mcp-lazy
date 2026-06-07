# Agent Notes

## Manual Cua Driver Acceptance Test

Use local/private values only in your working Codex config. Keep committed
examples generic, for example `example-windows-host` and `/path/to/cua-driver`.

1. Install the wrapper locally:
   ```bash
   uv tool install --editable /path/to/cua-mcp-lazy
   ```
2. Configure Codex to run the wrapper around the real Cua Driver MCP command:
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
3. Disable or remove any direct Cua Driver MCP entry.
4. Restart Codex.
5. Before using any Cua Driver tool, verify there is no wrapper-owned SSH
   process:
   ```bash
   pgrep -af 'ssh .*cua-driver.* mcp' || true
   ```
   On the Windows VM, verify there is no idle `cua-driver.exe` process from the
   MCP server.
6. Confirm Cua Driver tools are visible from cached metadata in Codex.
7. Run a harmless smoke test through the Cua Driver MCP tools. A suitable check
   is to open Calculator, enter `1+2`, and confirm the result is `3`.
8. Verify the SSH/Cua Driver MCP process starts only when the live tool call is
   made.
9. Wait 60-90 seconds after the last Cua Driver call.
10. Verify the SSH process exits locally and the VM no longer has an idle
    wrapper-owned `cua-driver.exe` process.
11. Restart Codex while the VM is unavailable.
12. Confirm Codex starts, cached Cua Driver tools remain visible, and live Cua
    Driver calls fail with a clear MCP error.

## Unit And Fake Integration Tests

Run:

```bash
uv run --extra test pytest
```

The tests cover stdio framing, cache behavior, lazy child startup, cache refresh,
wrapped-command errors, and idle process shutdown with a fake MCP server.
