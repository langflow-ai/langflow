"""Automatic conversion between Message, JSON, and Table on an edge.

A connection between two of these types that don't match carries an
``autoConvert`` key in its edge data, naming the type the target receives::

    "autoConvert": {"version": 1, "to": "Message"}

The conversion is the one the Type Convert component makes, so replacing the
edge with that component doesn't change the result. The key travels with the
flow, so every runner converts the same way. An edge without it is still held to
strict type matching.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import pandas as pd

from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from lfx.schema.message import Message

AUTO_CONVERT_KEY = "autoConvert"
AUTO_CONVERT_VERSION = 1

# Every name a convertible type goes by, mapped to its current name.
_CONVERTIBLE_TYPES = {
    "Message": "Message",
    "JSON": "JSON",
    "Data": "JSON",
    "Table": "Table",
    "DataFrame": "Table",
}


class AutoConvertError(ValueError):
    """An edge's ``autoConvert`` is malformed, or its value can't be converted."""


@dataclass(frozen=True)
class AutoConvert:
    to: str


def convertible_type(types: Iterable[str] | None) -> str | None:
    """The current name of the first convertible type in ``types``, or None."""
    return next((_CONVERTIBLE_TYPES[t] for t in types or [] if t in _CONVERTIBLE_TYPES), None)


def parse_auto_convert(raw: Any) -> AutoConvert:
    if not isinstance(raw, dict):
        msg = "it must be an object"
        raise AutoConvertError(msg)
    version = raw.get("version", AUTO_CONVERT_VERSION)
    if version != AUTO_CONVERT_VERSION:
        msg = f"version {version!r} is not supported, so update Langflow to run this flow"
        raise AutoConvertError(msg)
    to = raw.get("to")
    if not isinstance(to, str) or to not in _CONVERTIBLE_TYPES:
        msg = f"it can't convert to {to!r}. Use Message, JSON, or Table"
        raise AutoConvertError(msg)
    return AutoConvert(to=_CONVERTIBLE_TYPES[to])


def auto_convert_problem(
    auto_convert: AutoConvert,
    *,
    output: Mapping[str, Any] | None,
    output_types: Iterable[str] | None,
    target_handle: Mapping[str, Any],
) -> str | None:
    """Why this edge can't convert its value, or None. Shared by ``Edge`` and ``lfx validate``."""
    # A Loop passes each item to its body, and collects the result, without reading
    # the edge, so a conversion on either connection would be skipped.
    if (output or {}).get("allows_loop"):
        return "a loop hands its items over directly, so they can't be converted"
    if "name" in target_handle:
        return "a loop collects its results directly, so they can't be converted"
    if convertible_type(output_types) is None:
        return "its output is not a Message, JSON, or Table"
    accepted = {_CONVERTIBLE_TYPES.get(t) for t in target_handle.get("inputTypes") or []}
    if auto_convert.to not in accepted:
        return f"the input doesn't accept {auto_convert.to}"
    return None


def _text_message(text: str) -> Message:
    return Data(data={"text": text}).to_message()


def convert_value(value: Any, to: str) -> Any:
    """Convert one output value to ``to``, the way the Type Convert component does."""
    # Imported here because component modules import the graph package.
    from lfx.components.processing.converter import convert_to_data, convert_to_dataframe, convert_to_message

    # An output that produced nothing has nothing to convert.
    if value is None:
        return None
    if isinstance(value, list):
        if to == "Message":
            return _text_message("\n".join(convert_value(item, to).text for item in value if item is not None))
        records = [convert_value(item, "JSON") for item in value if item is not None]
        return DataFrame(records) if to == "Table" else records
    if isinstance(value, str):
        value = _text_message(value)
    elif isinstance(value, pd.DataFrame) and not isinstance(value, DataFrame):
        value = DataFrame(value)
    if not isinstance(value, Data | DataFrame | dict):
        msg = f"expected a Message, JSON, or Table, got {type(value).__name__}"
        raise AutoConvertError(msg)

    if to == "Message":
        return convert_to_message(value)
    if to == "JSON":
        return convert_to_data(value, auto_parse=False)
    return convert_to_dataframe(value, auto_parse=False)
