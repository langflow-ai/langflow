"""Shared graph edits that supply variable names directly."""

from copy import deepcopy

import pytest
from langflow.utils.flow_secrets import HiddenFieldMetadataError, restore_redacted_flow_values


@pytest.mark.parametrize(
    "field",
    [
        {"value": "MY_SETTING", "load_from_db": True},
        {"type": "dict", "value": {"region": "MY_SETTING"}, "load_from_db_keys": ["region"]},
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
