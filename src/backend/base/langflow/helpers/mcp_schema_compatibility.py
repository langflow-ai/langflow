"""Compatibility warnings for the flat JSON Schema advertised by MCP tools."""

from __future__ import annotations

import json
from typing import Any, Literal

from jsonschema import Draft202012Validator
from typing_extensions import TypedDict


class MCPInputSchemaWarning(TypedDict):
    field: str
    kind: Literal["new_required_field", "optional_to_required", "enum_value_removed"]
    detail: str
    witness: dict[str, Any]


def _example_value(schema: dict[str, Any]) -> Any:
    if "enum" in schema:
        return schema["enum"][0]
    return {
        "string": "example",
        "integer": 0,
        "number": 0,
        "boolean": False,
        "array": [],
        "object": {},
    }.get(schema.get("type"))


def compare_mcp_input_schemas(
    published_schema: dict[str, Any] | None, draft_schema: dict[str, Any] | None
) -> list[MCPInputSchemaWarning]:
    """Report supported narrowing changes with a previously valid caller payload.

    This is deliberately not a general JSON Schema compatibility checker. The
    MCP producer emits flat object schemas with primitive/array property types.
    Report only changes for which we can construct and validate a witness.
    """
    if not published_schema or not draft_schema or published_schema == draft_schema:
        return []

    old_properties = published_schema.get("properties", {})
    new_properties = draft_schema.get("properties", {})
    old_required = set(published_schema.get("required", []))
    new_required = set(draft_schema.get("required", []))
    old_validator = Draft202012Validator(published_schema)
    new_validator = Draft202012Validator(draft_schema)
    baseline = {field: _example_value(old_properties.get(field, {})) for field in sorted(old_required)}
    warnings: list[MCPInputSchemaWarning] = []

    for field in sorted(new_required - old_required):
        if old_validator.is_valid(baseline) and not new_validator.is_valid(baseline):
            kind = "optional_to_required" if field in old_properties else "new_required_field"
            warnings.append(
                {
                    "field": field,
                    "kind": kind,
                    "detail": f"'{field}' is now required.",
                    "witness": baseline.copy(),
                }
            )

    for field in sorted(old_properties.keys() & new_properties.keys()):
        old_enum = old_properties[field].get("enum")
        new_enum = new_properties[field].get("enum")
        if not isinstance(old_enum, list) or not isinstance(new_enum, list):
            continue
        enum_validator = Draft202012Validator({"enum": new_enum})
        for value in sorted(old_enum, key=lambda value: json.dumps(value, sort_keys=True)):
            if enum_validator.is_valid(value):
                continue
            witness = {**baseline, field: value}
            if old_validator.is_valid(witness) and not new_validator.is_valid(witness):
                warnings.append(
                    {
                        "field": field,
                        "kind": "enum_value_removed",
                        "detail": f"'{field}' no longer accepts {json.dumps(value, sort_keys=True)}.",
                        "witness": witness,
                    }
                )
    return warnings
