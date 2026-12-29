"""Shared graph edits that supply variable names directly."""

from copy import deepcopy

import pytest
from langflow.utils.flow_secrets import HiddenFieldMetadataError, restore_redacted_flow_values


@pytest.mark.parametrize(
    "field",
    [
        {"value": "MY_SETTING", "load_from_db": True},
        {"type": "dict", "value": {"region": "MY_SETTING"}, "load_from_db_keys": ["region"]},
        {"type": "dict", "value": [{"region": "MY_SETTING"}], "load_from_db_keys": ["region"]},
        {"type": "dict", "value": [{"key": "region", "value": "MY_SETTING"}], "load_from_db_keys": ["region"]},
        {
            "type": "table",
            "table_schema": [{"name": "region", "load_from_db": True}],
            "value": [{"region": "MY_SETTING"}],
        },
    ],
)
def test_editor_cannot_add_variable_bindings_to_a_new_node(field: dict) -> None:
    stored = {"nodes": [], "edges": []}
    incoming = {"nodes": [{"id": "new", "data": {"node": {"template": {"input": field}}}}], "edges": []}

    with pytest.raises(HiddenFieldMetadataError):
        restore_redacted_flow_values(incoming, stored)
    with pytest.raises(HiddenFieldMetadataError):
        restore_redacted_flow_values(incoming, None)


def test_editor_supplying_original_variable_name_can_only_change_layout() -> None:
    fields = {
        "api_key": {"password": True, "value": "MY_SETTING", "load_from_db": True},
        "model_name": {"value": "original"},
    }
    stored = {"nodes": [{"id": "one", "data": {"node": {"template": fields}}}], "edges": []}
    incoming: dict = deepcopy(stored)
    incoming["nodes"][0]["position"] = {"x": 20, "y": 30}
    assert restore_redacted_flow_values(incoming, stored) == incoming

    incoming["nodes"][0]["data"]["node"]["template"]["model_name"]["value"] = "different"
    with pytest.raises(HiddenFieldMetadataError):
        restore_redacted_flow_values(incoming, stored)


def test_editor_can_change_an_explicitly_literal_table_cell() -> None:
    field = {
        "type": "table",
        "table_schema": [{"name": "region", "load_from_db": True}],
        "value": [{"region": "east", "__load_from_db_fields": {"region": False}}],
    }
    incoming = {"nodes": [{"id": "new", "data": {"node": {"template": {"input": field}}}}], "edges": []}
    assert restore_redacted_flow_values(incoming, {"nodes": [], "edges": []}) == incoming


def test_grouped_variable_binding_allows_only_node_layout_edits() -> None:
    fields = {"variable": {"value": "MY_SETTING", "load_from_db": True}, "style": {"value": "original"}}
    child = {"id": "child", "data": {"node": {"template": fields}}}
    group = {"id": "group", "data": {"node": {"flow": {"data": {"nodes": [child], "edges": []}}}}}
    stored = {"nodes": [group]}
    incoming: dict = deepcopy(stored)
    moved = incoming["nodes"][0]["data"]["node"]["flow"]["data"]["nodes"][0]
    moved["position"] = {"x": 30, "y": 40}
    moved["style"] = {"width": 200}

    restored = restore_redacted_flow_values(incoming, stored)
    assert restored == incoming
    assert "position" not in child
    moved["data"]["node"]["template"]["style"]["value"] = "different"
    with pytest.raises(HiddenFieldMetadataError):
        restore_redacted_flow_values(incoming, stored)


@pytest.mark.parametrize("stored", [None, {"nodes": []}])
def test_invalid_node_collection_raises_a_controlled_edit_error(stored: dict | None) -> None:
    with pytest.raises(HiddenFieldMetadataError):
        restore_redacted_flow_values({"nodes": 5}, stored)


@pytest.mark.parametrize(
    "field",
    [
        {"load_from_db": True, "value": ""},
        {"load_from_db": True, "value": None},
        {"type": "dict", "load_from_db_keys": ["region"], "value": {"region": "", "other": "literal"}},
        {"type": "dict", "load_from_db_keys": ["region"], "value": [{"key": "region", "value": ""}]},
        {
            "type": "table",
            "table_schema": [{"name": "region", "load_from_db": True}],
            "value": [{"region": ""}],
        },
    ],
)
def test_empty_lookups_allow_literal_edits(field: dict) -> None:
    fields = {"input": field, "label": {"value": "original"}}
    stored = {"nodes": [{"id": "one", "data": {"node": {"template": fields}}}]}
    incoming: dict = deepcopy(stored)
    incoming["nodes"][0]["data"]["node"]["template"]["label"]["value"] = "updated"
    assert restore_redacted_flow_values(incoming, stored) == incoming
