"""Rendering for user-written ``str.format``-style templates.

A replacement field in a Python format string can read attributes and items of the
value it names, such as ``{value.attribute}`` or ``{value[key]}``. Templates written in
a component field should only substitute the values they are given, so the formatter
here accepts top-level field names only. Conversions (``{text!r}``), format specifiers
(``{value:>10}``), and escaped braces (``{{`` and ``}}``) work as they do in
``str.format``.
"""

from collections.abc import Mapping
from string import Formatter
from typing import Any


class TopLevelFieldFormatter(Formatter):
    """A ``string.Formatter`` that only replaces top-level, named fields."""

    def get_field(self, field_name, args, kwargs):
        # This hook also runs for replacement fields nested inside a format specifier.
        if "." in field_name or "[" in field_name:
            msg = (
                "Templates only support top-level field names. "
                f"To replace {{{field_name}}}, extract the value into its own field first, "
                "for example with a Data Operations component."
            )
            raise ValueError(msg)
        return super().get_field(field_name, args, kwargs)

    def get_value(self, key, args, kwargs):
        if isinstance(key, int):
            # Same error as ``str.format_map`` for ``{}`` and ``{0}``.
            msg = "Format string contains positional fields"
            raise ValueError(msg)  # noqa: TRY004
        return super().get_value(key, args, kwargs)


_FORMATTER = TopLevelFieldFormatter()


def format_template(template: str, values: Mapping[str, Any]) -> str:
    """Render ``template`` with ``values``, replacing top-level field names only.

    A missing field is looked up with ``values[name]``. A plain ``dict`` raises
    ``KeyError`` and a mapping that defines ``__missing__`` supplies its default, the
    same as ``str.format_map``.

    Raises:
        ValueError: If a field reads an attribute or an item, or is positional.
    """
    return _FORMATTER.vformat(template, (), values)
