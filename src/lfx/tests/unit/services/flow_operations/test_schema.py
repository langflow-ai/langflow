"""The node schema file and the keyed lists it declares."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from lfx.services.flow_operations import KeyedList, load_node_schema
from lfx.services.flow_operations.schema import NODE_SCHEMA_PATH


def _node(template: dict) -> dict:
    return {"id": "n", "data": {"node": {"template": template, "outputs": []}}}


def test_schema_file_is_versioned_json():
    raw = json.loads(NODE_SCHEMA_PATH.read_text(encoding="utf-8"))

    native_model = (
        Path(__file__).resolve().parents[5] / "langflow-rs" / "crates" / "lfwriter" / "src" / "flow" / "model.json"
    )
    assert NODE_SCHEMA_PATH.read_bytes() == native_model.read_bytes()
    assert raw["version"] == 2
    assert load_node_schema().version == 2


def test_view_state_matches_the_protocol():
    schema = load_node_schema()

    assert schema.flow_graph_keys == {"nodes", "edges"}
    assert schema.is_flow_view_state("viewport")
    assert schema.is_flow_view_state("description")
    assert not schema.is_flow_view_state("nodes")
    assert schema.node_view_state == {"selected", "dragging", "resizing", "measured", "width", "height"}
    assert schema.node_view_state_paths == (("data", "node", "last_updated"), ("data", "node", "lf_version"))
    assert schema.edge_view_state == {"selected", "animated", "className"}
    assert "options" in schema.field_view_state
    assert "value" not in schema.field_view_state


@pytest.mark.parametrize(
    ("field", "expected_kind"),
    [
        ({"type": "table", "value": []}, "table"),
        ({"_input_type": "TableInput", "value": []}, "table"),
        ({"type": "str", "value": []}, None),
    ],
)
def test_table_values_are_keyed_by_field_type(field, expected_kind):
    keyed = load_node_schema().keyed_list_at(_node({"f": field}), ("data", "node", "template", "f", "value"))

    assert (keyed.kind if keyed else None) == expected_kind


def test_natural_key_lists():
    schema = load_node_schema()
    node = _node({"tools_metadata": {"type": "tools", "value": []}})

    outputs = schema.keyed_list_at(node, ("data", "node", "outputs"))
    tools = schema.keyed_list_at(node, ("data", "node", "template", "tools_metadata", "value"))

    assert outputs == KeyedList(kind="natural", key=("name",))
    assert tools == KeyedList(kind="natural", key=("tags", 0))
    assert tools.key_of({"name": "renamed", "tags": ["search"]}) == "search"
    assert tools.key_of({"name": "untagged", "tags": []}) is None
    assert schema.keyed_list_at(node, ("data", "node", "base_classes")) is None
