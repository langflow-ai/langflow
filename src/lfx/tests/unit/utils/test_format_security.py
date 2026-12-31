"""Tests for lfx.utils.format_security.format_template.

A template written in a component field may only substitute the values it is given.
A field that reads an attribute or an item of a value must be refused, while the rest
of the ``str.format`` syntax keeps working.
"""

from collections import defaultdict
from uuid import UUID

import pytest
from lfx.utils.format_security import TopLevelFieldFormatter, format_template

MESSAGE_ID = UUID("12345678-1234-5678-1234-567812345678")


class _Record:
    label = "attribute value"


class TestSupportedSyntax:
    def test_replaces_named_fields(self):
        assert format_template("{sender_name}: {text}", {"sender_name": "User", "text": "hi"}) == "User: hi"

    def test_renders_non_string_values_as_str_format_does(self):
        values = {"id": MESSAGE_ID, "count": 3, "ratio": 0.5, "ok": True, "missing": None, "items": [1, 2]}
        template = "{id}|{count}|{ratio}|{ok}|{missing}|{items}"

        assert format_template(template, values) == template.format(**values)
        assert format_template("{id}", values) == "12345678-1234-5678-1234-567812345678"

    @pytest.mark.parametrize(
        "template",
        ["{value:>10}", "{value:<6}|", "{count:05d}", "{ratio:.2f}", "{value!r}", "{value!s:>8}", "{id!r}"],
    )
    def test_keeps_conversions_and_format_specifiers(self, template):
        values = {"value": "abc", "count": 42, "ratio": 3.14159, "id": MESSAGE_ID}

        assert format_template(template, values) == template.format(**values)

    def test_keeps_a_top_level_field_nested_in_a_format_specifier(self):
        assert format_template("{value:>{width}}", {"value": "abc", "width": 6}) == "   abc"

    def test_keeps_escaped_braces(self):
        assert format_template('{{"name": "{name}"}}', {"name": "Ana"}) == '{"name": "Ana"}'
        assert format_template("{{text}}", {"text": "ignored"}) == "{text}"

    def test_returns_text_without_fields_unchanged(self):
        assert format_template("no fields here", {}) == "no fields here"


class TestMissingFields:
    def test_plain_dict_raises_key_error(self):
        with pytest.raises(KeyError, match="missing"):
            format_template("{missing}", {"text": "hi"})

    def test_mapping_default_is_used(self):
        assert format_template("Hello {missing}!", defaultdict(str, {"text": "hi"})) == "Hello !"


class TestRefusedFields:
    @pytest.mark.parametrize(
        "template",
        [
            "{record.label}",
            "{record.__class__}",
            "{id.__class__.__name__}",
            "{id.hex}",
            "{mapping[key]}",
            "{items[0]}",
            "{record.__dict__[label]}",
            "{text:{record.label}}",
            "{text:>{items[0]}}",
            "{record.label!r}",
            "{missing.label}",
        ],
    )
    def test_refuses_attribute_and_item_access(self, template):
        values = defaultdict(
            str,
            {"record": _Record(), "id": MESSAGE_ID, "mapping": {"key": "item value"}, "items": [4], "text": "hi"},
        )

        with pytest.raises(ValueError, match=r"Templates only support top-level field names\."):
            format_template(template, values)

    def test_error_names_the_field(self):
        with pytest.raises(ValueError, match="top-level field names") as raised:
            format_template("{sender}: {id.hex}", {"sender": "User", "id": MESSAGE_ID})

        assert "{id.hex}" in str(raised.value)

    def test_refused_field_value_is_not_read(self):
        with pytest.raises(ValueError, match="top-level field names") as raised:
            format_template("{record.label}", {"record": _Record()})

        assert _Record.label not in str(raised.value)

    @pytest.mark.parametrize("template", ["{}", "{0}", "{text} {0}", "{0.label}"])
    def test_refuses_positional_fields(self, template):
        with pytest.raises(ValueError, match=r"positional fields|top-level field names"):
            format_template(template, {"text": "hi", "0": "zero"})

    def test_formatter_refuses_traversal_of_positional_arguments(self):
        with pytest.raises(ValueError, match="top-level field names"):
            TopLevelFieldFormatter().format("{0.label}", _Record())
