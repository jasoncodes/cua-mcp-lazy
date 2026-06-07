from __future__ import annotations

import asyncio
import json
from typing import Any, BinaryIO


JsonMessage = dict[str, Any]


def encode_message(message: JsonMessage) -> bytes:
    body = json.dumps(message, separators=(",", ":")).encode("utf-8")
    return b"Content-Length: " + str(len(body)).encode("ascii") + b"\r\n\r\n" + body


def encode_json_line(message: JsonMessage) -> bytes:
    return json.dumps(message, separators=(",", ":")).encode("utf-8") + b"\n"


def write_message(stream: BinaryIO, message: JsonMessage) -> None:
    stream.write(encode_message(message))
    stream.flush()


def write_json_line(stream: BinaryIO, message: JsonMessage) -> None:
    stream.write(encode_json_line(message))
    stream.flush()


async def write_async(writer: asyncio.StreamWriter, message: JsonMessage) -> None:
    writer.write(encode_message(message))
    await writer.drain()


async def write_json_line_async(writer: asyncio.StreamWriter, message: JsonMessage) -> None:
    writer.write(encode_json_line(message))
    await writer.drain()


def decode_body(body: bytes) -> JsonMessage:
    decoded = json.loads(body.decode("utf-8"))
    if not isinstance(decoded, dict):
        raise ValueError("MCP message must be a JSON object")
    return decoded


def read_message(stream: BinaryIO) -> JsonMessage | None:
    first = stream.readline()
    if not first:
        return None
    if first.startswith(b"Content-Length:"):
        length = int(first.split(b":", 1)[1].strip())
        while True:
            line = stream.readline()
            if line in (b"\r\n", b"\n", b""):
                break
        return decode_body(stream.read(length))
    return decode_body(first)


async def read_async(reader: asyncio.StreamReader) -> JsonMessage | None:
    first = await reader.readline()
    if not first:
        return None
    if first.startswith(b"Content-Length:"):
        length = int(first.split(b":", 1)[1].strip())
        while True:
            line = await reader.readline()
            if line in (b"\r\n", b"\n", b""):
                break
        return decode_body(await reader.readexactly(length))
    return decode_body(first)
