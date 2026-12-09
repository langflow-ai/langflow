"""Shipped slot defaults are runnable graphs, not empty placeholders."""

import pytest
from lfx.graph.graph.base import Graph
from lfx.projects.baselines import build_slot_baseline
from lfx.projects.bindings import FlowBinding, flow_revision, instruction_outputs
from lfx.projects.builtin_slots import HARNESS_BINDING_SLOTS
from lfx.projects.flow_slots import HarnessContract, binding_outputs, harness_contract
from lfx.projects.registry import all_slots, get_project_type, get_slot


@pytest.mark.parametrize(
    "text", ["Cite primary sources.", 'Use {current_date}. Return {"sources": []}. Keep {{literal}}.']
)
async def test_baseline_resolves_the_registered_contract_and_executes(text):
    contract = get_slot("Instructions")
    baseline = build_slot_baseline(contract.default_flow_ref, text)
    assert baseline["data"]["nodes"][0]["data"]["node"]["display_name"] == "Prompt Template"
    outputs = instruction_outputs(baseline["data"])
    assert len(outputs) == 1
    graph = Graph.from_payload(baseline["data"])
    results = [result async for result in graph.async_start()]
    assert any(getattr(result, "valid", False) for result in results)
    terminal = graph.get_vertex(outputs[0]["node_id"])
    assert terminal.custom_component.get_output("prompt").value.text == text


def test_unknown_baselines_cannot_import_code():
    with pytest.raises(ValueError, match="working baseline"):
        build_slot_baseline("arbitrary.module:factory")


def test_whitespace_instructions_are_not_an_eligible_output():
    baseline = build_slot_baseline("builtin:instructions", "Real instructions")
    baseline["data"]["nodes"][0]["data"]["node"]["template"]["template"]["value"] = "   "
    with pytest.raises(ValueError, match="Configure"):
        instruction_outputs(baseline["data"])


def test_context_baseline_preserves_the_current_strategy_and_turn_count():
    flow = build_slot_baseline(
        "builtin:context", initial_config={"context_strategy": "recent_turns", "context_turns": 3}
    )
    template = flow["data"]["nodes"][-1]["data"]["node"]["template"]
    assert template["strategy"]["value"] == "recent_turns"
    assert template["turns"]["value"] == 3


async def test_context_baseline_preview_preserves_message_records():
    baseline = build_slot_baseline("builtin:context")
    graph = Graph.from_payload(baseline["data"])
    results = [result async for result in graph.async_start()]
    terminal_id = baseline["data"]["nodes"][-1]["id"]
    terminal = graph.get_vertex(terminal_id)
    expected = terminal.custom_component.get_output("context").value.to_dict(orient="records")
    assert expected[0]["type"] == "human"
    assert expected[0]["data"]["content"]
    preview = next(result for result in results if getattr(result, "vertex", None) is terminal)
    assert preview.result_dict.model_dump()["outputs"]["context"]["message"] == expected


@pytest.mark.parametrize("value", [0, -1, "3", 1.5])
def test_context_baseline_rejects_invalid_turn_counts(value):
    with pytest.raises(ValueError, match="context_turns"):
        build_slot_baseline("builtin:context", initial_config={"context_turns": value})


def test_loop_baseline_is_the_packaged_loop_as_blocks_and_binds_through_the_harness_field():
    contract = get_slot("AgenticLoop")
    data = build_slot_baseline(contract.default_flow_ref)["data"]

    assert sorted(node["data"]["type"] for node in data["nodes"]) == [
        "AgentContext",
        "AgentStepComponent",
        "ChatOutput",
        "ExecuteToolComponent",
        "WhileLoopComponent",
    ]
    (output,) = binding_outputs("agentic_loop", data, project_type=get_project_type("agent-harness"))
    assert output["output_name"] == "last_message"
    assert output["display_name"] == "While Loop · Last Message"
    contract.validate_binding(
        data,
        FlowBinding(
            flow_id="loop", node_id=output["node_id"], output_name="last_message", revision=flow_revision(data)
        ),
    )


@pytest.mark.parametrize("slot", [slot for slot in all_slots() if slot.default_flow_ref], ids=lambda slot: slot.name)
def test_every_baseline_meets_its_slot_contract(slot):
    outputs, reason = slot.check_outputs(slot.build_baseline()["data"])
    assert outputs
    assert reason is None


def test_a_slot_flow_without_its_terminal_output_fails_with_the_slot_hint():
    data = build_slot_baseline("builtin:compaction")["data"]
    data["nodes"] = [node for node in data["nodes"] if node["data"]["type"] == "CompactionInput"]
    data["edges"] = []
    assert get_slot("Compactor").check_outputs(data) == ([], get_slot("Compactor").validation_hint)


@pytest.mark.parametrize("field_name", ["system_prompt", "hooks", "context_strategy", "compaction", "tool_policy"])
def test_a_baseline_stamp_names_its_slot_and_field(field_name):
    slot = HARNESS_BINDING_SLOTS[field_name]
    assert harness_contract(slot.build_baseline()["data"]) == HarnessContract(slot, field_name)


@pytest.mark.parametrize(
    "stamp",
    [
        None,
        "Compactor",
        {"slot": "Compactor"},
        {"slot": "Compactor", "field_name": ""},
        {"slot": "Compactor", "field_name": ["compaction"]},
        {"slot": "NotASlot", "field_name": "compaction"},
        {"slot": ["Compactor"], "field_name": "compaction"},
    ],
)
def test_a_stamp_without_a_registered_slot_or_a_field_is_no_stamp(stamp):
    assert harness_contract({"nodes": [], "edges": [], "harness_contract": stamp}) is None
