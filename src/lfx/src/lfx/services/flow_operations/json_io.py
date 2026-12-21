"""Reading the engine's arguments and writing its results, as the Rust binding does.

An argument that is ``bytes`` is UTF-8 JSON text. Any other argument is the
JSON value itself (dict, list, tuple, str, int, float, bool or None), read
with the limits of the JSON parser: at most 127 levels deep, no lone
surrogate, and finite numbers. A ``str`` is a JSON string, never text to
parse. A value that breaks a limit is refused as an invalid graph, with the
same error as text that does not parse; a key that is not a ``str``, or a
value of another type, is a ``TypeError``.

Python integers must fit a signed or unsigned 64-bit value. JSON text can
also represent larger integers as finite doubles. All readers reject text
with numbers outside that range.

Reading a value copies it, so the engine never shares a container with its
caller: a later change to the argument cannot change the engine's graph, and
a change to a result cannot either. Results are copied out the same way.
"""

from __future__ import annotations

import json
import re
from json.encoder import encode_basestring_ascii as _ascii_string
from typing import Any, NoReturn

import orjson

from lfx.services.flow_operations.exceptions import FlowDataValidationError, FlowOperationValidationError
from lfx.services.flow_operations.limits import MAX_DEPTH

_SURROGATE = re.compile("[\ud800-\udfff]")
_U64_END = 2**64
_I64_START = -(2**63)
_NEGATIVE_ZERO = re.compile(rb"-0(?=\s*[,}\]]|\s*$)")
_NUMBER = re.compile(r"[-+0-9.eE]+")


def _not_json(why: str) -> FlowDataValidationError:
    return FlowDataValidationError(f"flow data is not valid JSON: {why}")


def _refuse(why: str) -> NoReturn:
    raise _not_json(why)


def checked_integer(value: int) -> int:
    """Check the integer range of a Python value passed to the Rust binding."""
    if not _I64_START <= value < _U64_END:
        _refuse("integer exceeds the 64-bit range. Use a string to keep its exact digits")
    return value


def _parse_integer(digits: str) -> int | float:
    if digits == "-0":
        return -0.0
    if len(digits) <= len(str(_U64_END)):
        value = int(digits)
        if _I64_START <= value < _U64_END:
            return value
    return float(digits)


def parse_text(text: bytes) -> Any:
    """Read JSON text with the numeric and nesting limits of the Rust reader."""
    try:
        value = orjson.loads(text)
    except orjson.JSONDecodeError as error:
        # serde_json reports the last byte of the number. orjson points to its first character.
        if "infinity" in error.msg and (number := _NUMBER.match(error.doc, error.pos)):
            line = error.doc.rfind("\n", 0, error.pos) + 1
            column = len(error.doc[line : number.end()].encode())
            msg = f"number out of range at line {error.lineno} column {column}"
            raise ValueError(msg) from None
        raise
    # orjson reads the integer token -0 as 0. Rust preserves its sign as a float.
    if b"-0" in text and _NEGATIVE_ZERO.search(text):
        value = json.loads(text, parse_int=_parse_integer)
    stack = [(value, 0)]
    while stack:
        item, depth = stack.pop()
        if not isinstance(item, (dict, list)):
            continue
        if depth >= MAX_DEPTH:
            msg = f"nested more than {MAX_DEPTH} levels deep"
            raise ValueError(msg)
        children = item.values() if isinstance(item, dict) else item
        stack.extend((child, depth + 1) for child in children if isinstance(child, (dict, list)))
    return value


def read_data(value: Any) -> Any:
    """Read a graph or other data, reporting invalid JSON as a graph error."""
    if isinstance(value, (bytes, bytearray, memoryview)):
        try:
            return parse_text(bytes(value))
        except (ValueError, RecursionError) as error:
            raise _not_json(str(error)) from None
    return read_value(value)


def read_operations(value: Any) -> Any:
    """A list of operations, before it is parsed: invalid operations when its text is not JSON or holds a number
    too large for a double.
    """  # noqa: D205
    if isinstance(value, (bytes, bytearray, memoryview)):
        try:
            return parse_text(bytes(value))
        except (ValueError, RecursionError, UnicodeDecodeError) as error:
            msg = f"operations are not valid JSON: {error}"
            raise FlowOperationValidationError(msg) from None
    return read_value(value)


def read_value(value: Any, depth: int = 0) -> Any:
    """A copy of a Python value read as JSON, with the limits of the JSON parser."""
    cls = value.__class__
    if cls is dict:
        if depth >= MAX_DEPTH:
            _refuse(f"nested more than {MAX_DEPTH} levels deep")
        out = {}
        child_depth = depth + 1
        for key, item in value.items():
            if key.__class__ is not str:
                key = _key(key)  # noqa: PLW2901
            elif not key.isascii() and _SURROGATE.search(key):
                _refuse("a string holds a lone surrogate")
            item_cls = item.__class__
            if item_cls is str:
                if not item.isascii() and _SURROGATE.search(item):
                    _refuse("a string holds a lone surrogate")
                out[key] = item
            elif item_cls is int:
                out[key] = checked_integer(item)
            elif item_cls is bool or item is None:
                out[key] = item
            elif item_cls is float:
                if item - item != 0.0:
                    _refuse("NaN and Infinity are not JSON numbers")
                out[key] = item
            else:
                out[key] = read_value(item, child_depth)
        return out
    if cls is list or cls is tuple:
        if depth >= MAX_DEPTH:
            _refuse(f"nested more than {MAX_DEPTH} levels deep")
        return [read_value(item, depth + 1) for item in value]
    if cls is str:
        if not value.isascii() and _SURROGATE.search(value):
            _refuse("a string holds a lone surrogate")
        return value
    if cls is int:
        return checked_integer(value)
    if cls is bool or value is None:
        return value
    if cls is float:
        if value - value != 0.0:
            _refuse("NaN and Infinity are not JSON numbers")
        return value
    return _read_subclass(value, depth)


def _key(key: Any) -> str:
    if not isinstance(key, str):
        msg = "a JSON object's keys must be str"
        raise TypeError(msg)
    key = str(key)
    if not key.isascii() and _SURROGATE.search(key):
        _refuse("a string holds a lone surrogate")
    return key


def _read_subclass(value: Any, depth: int) -> Any:
    """A value of a subclass of a JSON type, read as that type."""
    if isinstance(value, str):
        return read_value(str(value), depth)
    if isinstance(value, dict):
        return read_value(dict(value), depth)
    if isinstance(value, (list, tuple)):
        return read_value(list(value), depth)
    if isinstance(value, bool):
        return bool(value)
    if isinstance(value, int):
        return checked_integer(int(value))
    if isinstance(value, float):
        return read_value(float(value), depth)
    msg = f"{type(value).__name__} is not a JSON value"
    raise TypeError(msg)


def copy_json(value: Any) -> Any:
    """A copy of a JSON value that shares no container with it. Strings and numbers cannot change: they are shared."""
    cls = value.__class__
    if cls is dict:
        out = {}
        for key, item in value.items():
            item_cls = item.__class__
            if item_cls is dict or item_cls is list:
                out[key] = copy_json(item)
            else:
                out[key] = item
        return out
    if cls is list:
        return [copy_json(item) if item.__class__ is dict or item.__class__ is list else item for item in value]
    return value


# --- Writing JSON text -----------------------------------------------------------------------
#
# The engine writes the text the Rust engine writes: no spaces, and ASCII only, every other
# character escaped as ``\uXXXX`` in lower-case hex (a pair of escapes above U+FFFF), as
# ``json.dumps`` writes by default and as stored flows hold it. orjson writes everything else as
# the Rust engine does (numbers, and the escapes of quotes, backslashes and control characters),
# but writes other characters as UTF-8. So orjson writes each node, edge and other top-level value,
# and the text of one that is not ASCII is encoded again as ASCII with ``backslashreplace``, which
# writes ``\uXXXX`` for a character from U+0100 to U+FFFF. Every edge holds such characters (each
# handle holds ``œ``), and many nodes do. A character below U+0100 or above U+FFFF, which
# ``backslashreplace`` writes in another form, is escaped first. This is faster than
# ``json.dumps``, which also writes some floats in another form (``1e-07`` for ``1e-7``), and
# faster than escaping each string that is not ASCII before orjson writes it, or escaping with a
# regular expression.

_ASCII_BYTES = bytes(range(128))
# The first bytes of the UTF-8 of a character from U+0080 to U+00FF, and above U+FFFF: no other
# byte of UTF-8 has these values.
_OTHER_LEADS = (b"\xc2", b"\xc3", b"\xf0", b"\xf1", b"\xf2", b"\xf3", b"\xf4")
# Up to this many characters are escaped by one pass each; more by one ``translate``, which reads
# every character more slowly.
_REPLACES = 16


def _piece(value: Any) -> bytes:
    """One value as ASCII JSON text."""
    data = orjson.dumps(value)
    if data.isascii():
        return data
    text = data.decode("utf-8")
    if any(lead in data for lead in _OTHER_LEADS):
        others = {
            character: _ascii_string(character)[1:-1]
            for character in set(data.translate(None, _ASCII_BYTES).decode("utf-8"))
            if character < "\u0100" or character > "\uffff"
        }
        if len(others) <= _REPLACES:
            for character, escape in others.items():
                text = text.replace(character, escape)
        else:
            text = text.translate({ord(character): escape for character, escape in others.items()})
    return text.encode("ascii", "backslashreplace")


def dump_bytes(value: Any) -> bytes:
    """JSON text of a value the engine holds, as the Rust engine writes it, as ASCII ``bytes``."""
    if value.__class__ is not dict:
        return _piece(value)
    # A graph's nodes and edges are written one by one, so only those that are not ASCII are encoded again. The
    # pieces are joined once: each join of a large graph's text copies all of it.
    parts: list[bytes] = []
    append = parts.append
    for key, item in value.items():
        append(b"," if parts else b"{")
        append(_piece(key))
        append(b":")
        if item.__class__ is list:
            append(b"[")
            for index, entry in enumerate(item):
                if index:
                    append(b",")
                append(_piece(entry))
            append(b"]")
        else:
            append(_piece(item))
    append(b"}" if parts else b"{}")
    return b"".join(parts)


def dumps(value: Any) -> str:
    """JSON text of a value the engine holds, as the Rust engine writes it: the same characters."""
    return dump_bytes(value).decode("ascii")
