"""Length-prefixed messages between the Editor process and a flow write worker."""

from __future__ import annotations

import asyncio
import struct
from time import monotonic_ns
from typing import Any

import orjson

_LENGTH = struct.Struct("!I")


def encode_frame(header: dict[str, Any], body: bytes = b"") -> bytes:
    payload = orjson.dumps(header) + b"\n" + body
    return _LENGTH.pack(len(payload)) + payload


async def read_frame(
    reader: asyncio.StreamReader, *, timing: dict[str, int] | None = None
) -> tuple[dict[str, Any], bytes] | None:
    try:
        length = await reader.readexactly(_LENGTH.size)
    except asyncio.IncompleteReadError as error:
        if error.partial:
            raise
        return None
    payload = await reader.readexactly(_LENGTH.unpack(length)[0])
    header, separator, body = payload.partition(b"\n")
    if not separator:
        msg = "Missing worker frame header terminator"
        raise ValueError(msg)
    if timing is None:
        return orjson.loads(header), body
    timing["editor_ipc_decode_start_ns"] = monotonic_ns()
    decoded = orjson.loads(header)
    timing["editor_ipc_decoded_ns"] = monotonic_ns()
    return decoded, body
