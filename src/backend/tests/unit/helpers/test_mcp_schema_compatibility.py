import pytest
from jsonschema import Draft202012Validator
from langflow.helpers.mcp_schema_compatibility import compare_mcp_input_schemas


def _schema(properties, required=()):
    return {"type": "object", "properties": properties, "required": list(required)}


STRING = {"type": "string"}
QUERY = _schema({"query": STRING}, ["query"])


@pytest.mark.parametrize(
    ("old", "new", "kind", "field"),
    [
        (QUERY, _schema({"query": STRING, "region": STRING}, ["query", "region"]), "new_required_field", "region"),
        (
            _schema({"query": STRING, "region": STRING}, ["query"]),
            _schema({"query": STRING, "region": STRING}, ["query", "region"]),
            "optional_to_required",
            "region",
        ),
        (
            _schema({"query": STRING, "region": {"enum": ["US", "EU"]}}, ["query"]),
            _schema({"query": STRING, "region": {"enum": ["US"]}}, ["query"]),
            "enum_value_removed",
            "region",
        ),
    ],
)
def test_breaking_change_has_validated_witness(old, new, kind, field):
    warnings = compare_mcp_input_schemas(old, new)
    assert len(warnings) == 1
    warning = warnings[0]
    assert (warning["kind"], warning["field"]) == (kind, field)
    assert Draft202012Validator(old).is_valid(warning["witness"])
    assert not Draft202012Validator(new).is_valid(warning["witness"])
    assert warnings == compare_mcp_input_schemas(old, new)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (None, QUERY),
        ({}, QUERY),
        (QUERY, {}),
        (QUERY, QUERY),
        (QUERY, _schema({"query": STRING, "region": STRING}, ["query"])),
        (
            _schema({"region": {"enum": ["US"]}}),
            _schema({"region": {"enum": ["US", "EU"]}}),
        ),
        (QUERY, _schema({"query": {"type": "integer"}}, ["query"])),
    ],
)
def test_no_warning_for_safe_or_out_of_scope_change(old, new):
    assert compare_mcp_input_schemas(old, new) == []
