"""Values set on a group reach the component inside it at any nesting depth (LE-3733).

Group shapes follow the frontend: a group's field is named ``{field}_{child_id}`` and carries
``proxy = {"id": child_id, "field": field}``. The outermost group's value wins, as in
``nodeWithGroupValues`` (src/frontend/src/utils/grouped-nodes.ts).
"""

import copy

import pytest
from lfx.graph.graph.utils import process_flow, update_template

LEAF_ID = "Agent-1"
APPROVAL_ON = [{"name": "fetch_content", "approval_actions": ["approve", "reject"]}]
APPROVAL_OFF = [{"name": "fetch_content", "approval_actions": []}]


def _leaf(prompt: str, tools: list[dict]) -> dict:
    template = {
        "system_prompt": {"type": "str", "name": "system_prompt", "show": True, "advanced": False, "value": prompt},
        "tools_metadata": {"type": "table", "name": "tools_metadata", "show": True, "advanced": True, "value": tools},
    }
    return {"id": LEAF_ID, "data": {"id": LEAF_ID, "type": "Agent", "node": {"template": template}}}


def _group(group_id: str, child: dict, values: dict[str, object] | None = None) -> dict:
    """Group ``child``, exposing each of its fields. ``values`` overrides a field by its leaf name."""
    values = values or {}
    child_id = child["id"]
    template = {}
    for name, field in child["data"]["node"]["template"].items():
        group_field = copy.deepcopy(field)
        group_field["proxy"] = {"id": child_id, "field": name}
        leaf_name = name.split(f"_{LEAF_ID}")[0]
        if leaf_name in values:
            group_field["value"] = copy.deepcopy(values[leaf_name])
        template[f"{name}_{child_id}"] = group_field
    return {
        "id": group_id,
        "data": {
            "id": group_id,
            "type": "GroupNode",
            "node": {"template": template, "flow": {"data": {"nodes": [child], "edges": []}}},
        },
    }


def _nest(leaf: dict, *levels: dict[str, object]) -> dict:
    """Wrap ``leaf`` once per entry, innermost first; each entry holds that group's own values."""
    node = leaf
    for depth, values in enumerate(levels, start=1):
        node = _group(f"Group-{depth}", node, values)
    return node


def _leaf_template(top: dict) -> dict:
    nodes = process_flow({"nodes": [top], "edges": []})["nodes"]
    assert [node["id"] for node in nodes] == [LEAF_ID]
    return nodes[0]["data"]["node"]["template"]


@pytest.mark.parametrize("depth", [1, 2, 3])
def test_should_reach_leaf_with_outer_string_value_at_any_depth(depth):
    levels = [{"system_prompt": f"stale-{i}"} for i in range(1, depth)] + [{"system_prompt": "outer"}]

    template = _leaf_template(_nest(_leaf("leaf", APPROVAL_OFF), *levels))

    assert template["system_prompt"]["value"] == "outer"


@pytest.mark.parametrize("depth", [1, 2, 3])
def test_should_turn_approval_on_at_leaf_when_outer_group_turns_it_on(depth):
    levels = [{"tools_metadata": APPROVAL_OFF}] * (depth - 1) + [{"tools_metadata": APPROVAL_ON}]

    template = _leaf_template(_nest(_leaf("leaf", APPROVAL_OFF), *levels))

    assert template["tools_metadata"]["value"] == APPROVAL_ON


@pytest.mark.parametrize("depth", [1, 2, 3])
def test_should_not_keep_stale_inner_approval_when_outer_group_turns_it_off(depth):
    levels = [{"tools_metadata": APPROVAL_ON}] * (depth - 1) + [{"tools_metadata": APPROVAL_OFF}]

    template = _leaf_template(_nest(_leaf("leaf", APPROVAL_ON), *levels))

    assert template["tools_metadata"]["value"] == APPROVAL_OFF


def test_should_keep_leaf_display_settings_when_value_comes_from_nested_group():
    template = _leaf_template(_nest(_leaf("leaf", APPROVAL_OFF), {}, {"system_prompt": "outer"}))

    assert template["system_prompt"]["show"] is True
    assert template["system_prompt"]["advanced"] is False
    assert template["tools_metadata"]["advanced"] is True


def test_should_keep_inner_group_proxy_when_writing_outer_value():
    inner = _group("Group-1", _leaf("leaf", APPROVAL_OFF), {"system_prompt": "inner"})
    outer = _group("Group-2", inner, {"system_prompt": "outer"})
    field_name = f"system_prompt_{LEAF_ID}"

    update_template(outer["data"]["node"]["template"], [inner])

    inner_field = inner["data"]["node"]["template"][field_name]
    assert inner_field["value"] == "outer"
    assert inner_field["proxy"] == {"id": LEAF_ID, "field": "system_prompt"}
    assert outer["data"]["node"]["template"][f"{field_name}_Group-1"]["proxy"] == {
        "id": "Group-1",
        "field": field_name,
    }


def test_should_skip_proxy_that_points_to_missing_node():
    leaf = _leaf("leaf", APPROVAL_OFF)
    template = {"ghost": {"value": "x", "proxy": {"id": "Missing-1", "field": "system_prompt"}}}

    update_template(template, [leaf])

    assert leaf == _leaf("leaf", APPROVAL_OFF)
