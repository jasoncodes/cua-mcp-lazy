from __future__ import annotations

import json
import os
import sys
import time


def read_message():
    first = sys.stdin.buffer.readline()
    if not first:
        return None
    input_log = os.environ.get("FAKE_MCP_INPUT_LOG")
    if input_log:
        with open(input_log, "ab") as handle:
            handle.write(first)
    if first.startswith(b"Content-Length:"):
        length = int(first.split(b":", 1)[1].strip())
        while True:
            line = sys.stdin.buffer.readline()
            if line in (b"\r\n", b"\n", b""):
                break
        return json.loads(sys.stdin.buffer.read(length).decode("utf-8"))
    return json.loads(first.decode("utf-8"))


def write_message(message):
    body = json.dumps(message, separators=(",", ":")).encode("utf-8")
    if os.environ.get("FAKE_MCP_JSON_LINES"):
        sys.stdout.buffer.write(body + b"\n")
        sys.stdout.buffer.flush()
        return
    sys.stdout.buffer.write(b"Content-Length: " + str(len(body)).encode("ascii") + b"\r\n\r\n" + body)
    sys.stdout.buffer.flush()


def main():
    marker = os.environ.get("FAKE_MCP_MARKER")
    if marker:
        with open(marker, "a", encoding="utf-8") as handle:
            handle.write("started\n")

    for message in iter(read_message, None):
        method = message.get("method")
        request_id = message.get("id")
        if request_id is None:
            continue
        if method == "initialize":
            result = {
                "protocolVersion": "2025-03-26",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "fake-cua", "version": os.environ.get("FAKE_MCP_VERSION", "1.0")},
            }
        elif method == "tools/list":
            tools_fail_file = os.environ.get("FAKE_MCP_TOOLS_FAIL_FILE")
            if tools_fail_file and os.path.exists(tools_fail_file):
                write_message({"jsonrpc": "2.0", "id": request_id, "error": {"code": -32001, "message": "tools unavailable"}})
                continue
            variant = os.environ.get("FAKE_MCP_SCHEMA_VARIANT", "default")
            properties = (
                {"host": {"type": "string"}}
                if variant == "collision"
                else {"expression": {"type": "string"}}
                if variant == "different"
                else {}
            )
            tools = [
                {
                    "name": "calculator_smoke",
                    "description": "fake smoke",
                    "inputSchema": {"type": "object", "properties": properties},
                }
            ]
            if os.environ.get("FAKE_MCP_PAGINATED_TOOLS"):
                if message.get("params", {}).get("cursor") == "page2":
                    tools = [
                        {
                            "name": "clipboard_smoke",
                            "description": "fake clipboard smoke",
                            "inputSchema": {"type": "object", "properties": {}},
                        }
                    ]
                    result = {"tools": tools}
                else:
                    result = {"tools": tools, "nextCursor": "page2"}
            else:
                result = {"tools": tools}
        elif method in {"prompts/list", "resources/list", "resources/templates/list"} and os.environ.get(
            "FAKE_MCP_UNSUPPORTED_DISCOVERY"
        ):
            write_message({"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": "not found"}})
            continue
        elif method == "prompts/list":
            result = {"prompts": []}
        elif method == "resources/list":
            result = {"resources": []}
        elif method == "resources/templates/list":
            result = {"resourceTemplates": []}
        elif method == "tools/call":
            text = "x" * 100_000 if os.environ.get("FAKE_MCP_LARGE_TOOL_RESPONSE") else "3"
            result = {"content": [{"type": "text", "text": text}]}
        else:
            write_message({"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": "not found"}})
            continue
        delay = float(os.environ.get("FAKE_MCP_DELAY", "0"))
        if delay:
            time.sleep(delay)
        write_message({"jsonrpc": "2.0", "id": request_id, "result": result})


if __name__ == "__main__":
    main()
