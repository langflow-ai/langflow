from __future__ import annotations

import re
from contextlib import suppress
from typing import Any

import meteorjson
from pydantic_core import from_json

_NUMBER_SHAPE = bytes.maketrans(b"123456789E", b"000000000e")
_LONG_INTEGER = re.compile(b"0" * 19)
_LARGE_EXPONENT = re.compile(rb"0e\+?0{3,}(?:[\s,\]}]|$)")


def _has_numeric_risk(data: bytes | bytearray) -> bool:
    """Check the source because duplicate keys can hide overflow in the parsed object."""
    shape = data.translate(_NUMBER_SHAPE)
    if _LARGE_EXPONENT.search(shape):
        return True
    return any(
        match.start() == 0 or shape[match.start() - 1] in b"[-,: \t\r\n" for match in _LONG_INTEGER.finditer(shape)
    )


def decode_json(data: str | bytes | bytearray | memoryview) -> Any:
    """Decode with jiter, preserving meteorjson's JSONDecodeError, numeric types and nesting limits.

    jiter keeps integers past 64 bits as int and reads overflowing numbers such as 1e400 as inf.
    """
    with suppress(ValueError, TypeError):
        raw = data.encode() if isinstance(data, str) else data
        if isinstance(raw, (bytes, bytearray)) and not _has_numeric_risk(raw):
            return from_json(raw, allow_inf_nan=False)
    return meteorjson.loads(data)
