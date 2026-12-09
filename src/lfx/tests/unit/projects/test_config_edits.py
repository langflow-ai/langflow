"""The config merge and slot-binding edits that the MCP tools share, without a server."""

import pytest
from lfx.projects.config_edits import bind_items, merge_config, parse_bindings

HOOK = {"on_event": "before_tool_call", "mode": "control", "on_failure": "stop"}
HINT = "Run check_slot_flow to see why"


def row(flow_id="flow-1", node_id="Node-1", output_name="decision", revision="r1"):
    return {
        "flow_id": flow_id,
        "flow_name": "Gate",
        "node_id": node_id,
        "output_name": output_name,
        "revision": revision,
    }


def test_a_merge_replaces_top_level_keys_and_a_null_removes_one():
    config = {"system_prompt": "Terse", "n_messages": 5, "flow_bindings": {"hooks": []}}
    merged = merge_config(config, {"system_prompt": "Kind", "n_messages": None, "absent": None, "tool_packs": []})
    assert merged == {"system_prompt": "Kind", "flow_bindings": {"hooks": []}, "tool_packs": []}
    assert config["n_messages"] == 5


def test_items_that_fit_the_schema_come_back_as_given():
    items = [
        {"field_name": "hooks", "flow_id": "a"},
        {"field_name": "tool_policy", "flow_id": "b", "options": None},
        {"field_name": "hooks", "flow_id": "c", "node_id": "n", "output_name": "o", "options": HOOK},
    ]
    assert parse_bindings(items) == items


@pytest.mark.parametrize(
    ("items", "problem"),
    [
        ([{"field_name": "hooks", "flow_id": "a", "on_event": "x"}], "(bindings.0.on_event: Extra inputs"),
        ([{"flow_id": "a"}], "(bindings.0.field_name: Field required)"),
        ([{"field_name": "hooks", "flow_id": 7}], "(bindings.0.flow_id: Input should be a valid string)"),
        ([{"field_name": "hooks", "flow_id": "a", "options": "x"}], "(bindings.0.options: Input should be a valid"),
        (["hooks"], "(bindings.0: Input should be a valid dictionary"),
        ({"field_name": "hooks", "flow_id": "a"}, "(bindings: Input should be a valid list)"),
    ],
)
def test_an_item_with_a_wrong_key_is_refused_by_name(items, problem):
    with pytest.raises(ValueError, match="A binding takes field_name and flow_id") as refused:
        parse_bindings(items)
    assert problem in str(refused.value)


def test_each_item_binds_its_output_at_the_current_revision_and_keeps_the_rest():
    config = {"system_prompt": "Terse", "flow_bindings": {"context_strategy": None}}
    candidates = {"hooks": [row(), row(flow_id="flow-2")], "tool_policy": [row(flow_id="flow-3", output_name="p")]}
    items = parse_bindings(
        [
            {"field_name": "hooks", "flow_id": "flow-1", "options": HOOK},
            {"field_name": "tool_policy", "flow_id": "flow-3"},
        ]
    )
    bound = bind_items(config, items, candidates, unmatched_hint=HINT)
    assert bound["system_prompt"] == "Terse"
    (hook,) = bound["flow_bindings"]["hooks"]
    assert (hook["flow_id"], hook["revision"], hook["on_event"]) == ("flow-1", "r1", "before_tool_call")
    assert bound["flow_bindings"]["tool_policy"]["flow_id"] == "flow-3"
    assert config["flow_bindings"] == {"context_strategy": None}

    rebound = bind_items(
        bound, [{"field_name": "hooks", "flow_id": "flow-1"}], {"hooks": [row(revision="r2")]}, unmatched_hint=HINT
    )
    assert [(hook["revision"], hook["mode"]) for hook in rebound["flow_bindings"]["hooks"]] == [("r2", "control")]


def test_an_item_that_matches_no_output_or_several_lists_the_choices():
    two = [row(), row(node_id="Node-2")]
    with pytest.raises(ValueError, match=r"^2 outputs .* Pass output_name or node_id .*'node_id': 'Node-2'"):
        bind_items(
            {}, [{"field_name": "hooks", "flow_id": "flow-1", "options": HOOK}], {"hooks": two}, unmatched_hint=HINT
        )
    with pytest.raises(ValueError, match=r"^0 outputs .* Run check_slot_flow to see why\. Candidates: .*'flow-1'"):
        bind_items({}, [{"field_name": "hooks", "flow_id": "other"}], {"hooks": two}, unmatched_hint=HINT)
    picked = bind_items(
        {},
        [{"field_name": "hooks", "flow_id": "flow-1", "node_id": "Node-2", "options": HOOK}],
        {"hooks": two},
        unmatched_hint=HINT,
    )
    assert picked["flow_bindings"]["hooks"][0]["node_id"] == "Node-2"
