from __future__ import annotations

from io import BytesIO

from cua_mcp_lazy.protocol import encode_json_line, encode_message, read_message, write_json_line, write_message


def test_content_length_round_trip() -> None:
    stream = BytesIO()
    write_message(stream, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    stream.seek(0)

    assert read_message(stream) == {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}


def test_newline_json_is_accepted() -> None:
    stream = BytesIO(b'{"jsonrpc":"2.0","id":2,"method":"initialize"}\n')

    assert read_message(stream) == {"jsonrpc": "2.0", "id": 2, "method": "initialize"}


def test_encoder_uses_content_length() -> None:
    encoded = encode_message({"jsonrpc": "2.0", "id": 1, "result": {}})

    assert encoded.startswith(b"Content-Length: ")
    assert b"\r\n\r\n" in encoded


def test_json_line_encoder_uses_plain_json_for_child_processes() -> None:
    encoded = encode_json_line({"jsonrpc": "2.0", "id": 1, "method": "initialize"})

    assert encoded.startswith(b'{"jsonrpc"')
    assert encoded.endswith(b"\n")
    assert b"Content-Length" not in encoded


def test_write_json_line_uses_plain_json() -> None:
    stream = BytesIO()
    write_json_line(stream, {"jsonrpc": "2.0", "id": 1, "result": {}})

    assert stream.getvalue() == b'{"jsonrpc":"2.0","id":1,"result":{}}\n'
