"""bind_flow_output composes a flow-outputs row into saved flow bindings, without a server."""

from copy import deepcopy

import pytest
from lfx.projects.flow_slots import OUTPUT_KEYS, ProjectFlowBindings, bind_flow_output

HOOK = {"on_event": "before_tool_call", "mode": "control", "on_failure": "stop"}


def row(flow_id="flow-1", output_name="decision", revision="r1", node_id="Node-1"):
    """A flow-outputs row: a binding plus display keys the binding must not keep."""
    return {
        "flow_id": flow_id,
        "flow_name": "Gate",
        "node_id": node_id,
        "output_name": output_name,
        "display_name": "Gate · Decision",
        "revision": revision,
    }


def row_binding(**changes):
    """The binding keys of ``row``."""
    return {key: value for key, value in row(**changes).items() if key not in {"flow_name", "display_name"}}


def bind(flow_bindings, field_name, candidate, options=None, *, live=None):
    """bind_flow_output with ``candidate`` as the only live output, unless ``live`` lists the live rows."""
    outputs = {tuple(each[key] for key in OUTPUT_KEYS) for each in live or [candidate]}
    return bind_flow_output(flow_bindings, field_name, candidate, options, live_outputs=outputs)


def test_a_single_field_keeps_only_its_binding_model():
    bound = bind({}, "context_strategy", row(), {"timeout_seconds": 20})
    assert bound == {
        "context_strategy": {
            "flow_id": "flow-1",
            "node_id": "Node-1",
            "output_name": "decision",
            "revision": "r1",
            "timeout_seconds": 20,
        }
    }
    ProjectFlowBindings.model_validate(bound)


def test_binding_the_same_output_again_is_idempotent_and_keeps_its_settings():
    once = bind({}, "hooks", row(), HOOK)
    assert bind(once, "hooks", row(), HOOK) == once
    saved = {"hooks": [{**once["hooks"][0], "version_id": "v1"}]}
    rebound = bind(saved, "hooks", row(revision="r2"))
    assert rebound == {"hooks": [{**once["hooks"][0], "revision": "r2"}]}
    assert bind(rebound, "hooks", row(revision="r2")) == rebound


def test_a_list_field_appends_another_output_in_order():
    first = bind({}, "hooks", row(), HOOK)
    both = bind(first, "hooks", row(flow_id="flow-2"), {"on_event": "after_tool_call"})
    assert [(hook["flow_id"], hook["on_event"]) for hook in both["hooks"]] == [
        ("flow-1", "before_tool_call"),
        ("flow-2", "after_tool_call"),
    ]


def test_an_appended_hook_runs_after_the_others():
    first = bind({"hooks": [{**row_binding(), **HOOK, "priority": 7}]}, "hooks", row(flow_id="flow-2"), HOOK)
    assert [hook["priority"] for hook in first["hooks"]] == [7, 8]
    chosen = bind(first, "hooks", row(flow_id="flow-3"), {**HOOK, "priority": -5})
    assert chosen["hooks"][-1]["priority"] == -5
    capped = bind({"hooks": [{**row_binding(), **HOOK, "priority": 10000}]}, "hooks", row(flow_id="flow-2"), HOOK)
    assert capped["hooks"][-1]["priority"] == 10000


def test_one_output_hooks_two_events_and_a_rebind_on_one_keeps_the_other():
    before = bind({}, "hooks", row(), HOOK)
    both = bind(before, "hooks", row(), {"on_event": "after_tool_call"})
    assert [(hook["on_event"], hook["priority"]) for hook in both["hooks"]] == [
        ("before_tool_call", 1),
        ("after_tool_call", 2),
    ]

    observe = {"on_event": "before_tool_call", "mode": "observe", "timeout_seconds": 5}
    rebound = bind(both, "hooks", row(), observe)
    assert rebound["hooks"] == [{**row_binding(), **observe, "priority": 1}, both["hooks"][1]]


def test_rebinding_without_options_moves_every_hook_of_the_output_to_the_new_revision():
    hooks = [
        {**row_binding(), **HOOK, "priority": 1},
        {**row_binding(), "on_event": "after_tool_call", "priority": 2},
        {**row_binding(flow_id="flow-2"), "on_event": "after_tool_call", "priority": 3},
    ]
    saved = deepcopy(hooks)
    edited = bind({"hooks": hooks}, "hooks", row(revision="r2"))
    assert edited["hooks"] == [{**saved[0], "revision": "r2"}, {**saved[1], "revision": "r2"}, saved[2]]
    assert hooks == saved


def test_a_single_field_keeps_settings_for_the_same_output_and_replaces_another():
    saved = bind({}, "compaction", row(), {"trigger_tokens": 500})
    assert bind(saved, "compaction", row(revision="r2"))["compaction"]["trigger_tokens"] == 500
    other = bind(saved, "compaction", row(flow_id="flow-2"))["compaction"]
    assert (other["flow_id"], "trigger_tokens" in other) == ("flow-2", False)


def test_a_rebind_follows_an_output_whose_node_was_replaced():
    # Rebuilding a flow from a spec gives every node a new id.
    policy = bind({}, "tool_policy", row(), {"timeout_seconds": 42})
    edited = bind(policy, "tool_policy", row(node_id="Node-2", revision="r2"))
    assert edited == {"tool_policy": {**row_binding(node_id="Node-2", revision="r2"), "timeout_seconds": 42}}

    hooks = [
        {**row_binding(), **HOOK, "priority": 1},
        {**row_binding(), "on_event": "after_tool_call", "priority": 2},
    ]
    refreshed = bind({"hooks": hooks}, "hooks", row(node_id="Node-2", revision="r2"))
    assert refreshed["hooks"] == [{**hook, "node_id": "Node-2", "revision": "r2"} for hook in hooks]

    observe = {"on_event": "before_tool_call", "mode": "observe"}
    replaced = bind({"hooks": hooks}, "hooks", row(node_id="Node-2", revision="r2"), observe)
    assert replaced["hooks"] == [
        {**row_binding(node_id="Node-2", revision="r2"), **observe, "priority": 1},
        hooks[1],
    ]


def test_another_live_node_with_the_same_output_name_keeps_its_binding():
    both = [row(), row(node_id="Node-2")]
    hooks = [{**row_binding(), **HOOK, "priority": 1}, {**row_binding(node_id="Node-2"), **HOOK, "priority": 2}]
    rebound = bind({"hooks": hooks}, "hooks", row(node_id="Node-2", revision="r2"), live=both)
    assert rebound["hooks"] == [hooks[0], {**hooks[1], "revision": "r2"}]

    policy = bind({}, "tool_policy", row(), {"timeout_seconds": 42}, live=both)
    assert bind(policy, "tool_policy", row(node_id="Node-2"), live=both) == {
        "tool_policy": row_binding(node_id="Node-2")
    }


def test_a_second_live_node_with_the_same_output_name_gets_its_own_hook():
    both = [row(), row(node_id="Node-2")]
    first = bind({}, "hooks", row(), HOOK, live=both)
    two = bind(first, "hooks", row(node_id="Node-2"), {"on_event": "before_tool_call", "mode": "observe"}, live=both)
    assert [(hook["node_id"], hook["mode"]) for hook in two["hooks"]] == [("Node-1", "control"), ("Node-2", "observe")]
    with pytest.raises(ValueError, match=r"Cannot bind hooks\. Pass its settings in options"):
        bind(first, "hooks", row(node_id="Node-2"), live=both)


def test_a_rebind_after_a_spec_edit_does_not_depend_on_item_order():
    # The edit replaced Node-1 with Node-2 and added Node-3, with the same output name.
    saved = bind({}, "hooks", row(), HOOK)
    live = [row(node_id="Node-2", revision="r2"), row(node_id="Node-3", revision="r2")]
    items = [(live[0], None), (live[1], {"on_event": "after_tool_call", "mode": "observe"})]

    def rebind(order):
        bindings = saved
        for candidate, options in order:
            bindings = bind(bindings, "hooks", candidate, options, live=live)
        return bindings["hooks"]

    hooks = rebind(items)
    assert rebind(reversed(items)) == hooks
    assert [(hook["node_id"], hook["on_event"], hook["mode"]) for hook in hooks] == [
        ("Node-2", "before_tool_call", "control"),
        ("Node-3", "after_tool_call", "observe"),
    ]


def test_empty_options_act_like_no_options():
    saved = bind({}, "compaction", row(), {"trigger_tokens": 500})
    assert bind(saved, "compaction", row(revision="r2"), {}) == bind(saved, "compaction", row(revision="r2"))


def test_a_refused_binding_names_its_cause_and_the_settings_to_pass():
    with pytest.raises(ValueError, match="Cannot bind hooks") as refused:
        bind({}, "hooks", row())
    message = str(refused.value)
    assert "flow_bindings.hooks.0.on_event: Field required" in message
    assert "options: on_event, priority, mode, timeout_seconds, on_failure" in message
    assert "errors.pydantic.dev" not in message


def test_other_fields_and_the_input_are_left_alone():
    saved = bind({}, "system_prompt", row())
    before = deepcopy(saved)
    bound = bind(saved, "agentic_loop", row(flow_id="loop"))
    assert saved == before
    assert bound["system_prompt"] == saved["system_prompt"]
    assert bound["agentic_loop"]["flow_id"] == "loop"


@pytest.mark.parametrize(
    ("field_name", "options", "cause"),
    [
        ("hooks", None, "on_event"),
        ("hooks", {**HOOK, "on_failure": "continue"}, "Controlling hooks must stop on failure"),
        ("tool_policy", {"retries": 2}, "Extra inputs are not permitted"),
        ("model", None, "not a flow binding field"),
    ],
)
def test_invalid_bindings_are_refused_with_their_cause(field_name, options, cause):
    with pytest.raises(ValueError, match=cause):
        bind({}, field_name, row(), options)
