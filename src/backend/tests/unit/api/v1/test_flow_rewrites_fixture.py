import json
import os
import re
from copy import deepcopy
from pathlib import Path
from uuid import UUID

from langflow.services.database.models.flow.utils import graph_change
from lfx.base.agents.hooks import HookBinding
from lfx.components.models_and_agents.agent import AgentComponent
from lfx.projects import apply_project_config, get_project_type
from lfx.projects.baselines import context_baseline, hook_baseline
from lfx.projects.bindings import FlowBinding, compose_instructions, flow_revision, instruction_outputs
from lfx.projects.builtin_slots import CONTEXT_MANAGER
from lfx.projects.context import ContextBinding, context_outputs
from lfx.projects.hooks import compose_hooks, hook_outputs
from lfx.projects.skills import HarnessSkills, compose_skills, skill_pack_manifest
from lfx.projects.tool_packs import ToolPackToolBinding, tool_pack_manifest
from lfx.projects.tools import compose_tools

from tests.unit.api.v1.test_project_config_write_through import echo_flow_data
from tests.unit.api.v1.test_project_instruction_bindings import instructions_data
from tests.unit.api.v1.test_project_save_reply import KINDS, apply_change, by_id

FIXTURE = Path(__file__).resolve().parents[5] / "frontend/src/utils/__tests__/fixtures/flow-rewrites.json"


def stable_ids(value):
    text = json.dumps(value)
    for index, node_id in enumerate(dict.fromkeys(re.findall(r'"id": "([A-Za-z]+-[A-Za-z0-9]{5})"', text)), 1):
        text = text.replace(node_id, f"{node_id.split('-')[0]}-{index}")
    return json.loads(text)


def composed_pairs() -> dict[str, tuple[dict, dict]]:
    agent = AgentComponent().to_frontend_node()
    agent["id"] = agent["data"]["id"] = "Agent-1"
    agent["position"] = {"x": 900, "y": 200}
    template = agent["data"]["node"]["template"]
    template["input_value"]["value"] = ""
    base = {"nodes": [agent], "edges": []}
    ids = {"project_id": "project", "agent_id": "Agent-1"}
    tool = {"id": "8f1c4c56-0d0e-4f5b-9a57-2c1f7f1d0a01", "name": "Echo", "data": echo_flow_data()}
    with_tool = compose_tools(base, **ids, targets=[tool])
    manifest = tool_pack_manifest(
        project_id=UUID("8f1c4c56-0d0e-4f5b-9a57-2c1f7f1d0a02"),
        name="Shared tools",
        config={"tools": [tool["id"]]},
        flows=[tool],
    )
    pack_binding = ToolPackToolBinding(
        reference=manifest.reference, tool=manifest.tools[0], version_id=UUID("8f1c4c56-0d0e-4f5b-9a57-2c1f7f1d0a03")
    )
    hook_source = stable_ids(hook_baseline()["data"])
    hook_output = hook_outputs(hook_source)[0]
    hook = HookBinding(
        flow_id="hook-flow",
        node_id=hook_output["node_id"],
        output_name=hook_output["output_name"],
        revision=flow_revision(hook_source),
        on_event="before_llm_call",
    )
    hooked = compose_hooks(base, **ids, bindings=[hook])
    instructions = instructions_data()
    instructions_output = instruction_outputs(instructions)[0]
    instructions_binding = FlowBinding(
        flow_id="instructions-flow",
        node_id=instructions_output["node_id"],
        output_name=instructions_output["output_name"],
        revision=flow_revision(instructions),
    )
    skills = HarnessSkills(
        packs=(
            skill_pack_manifest(
                UUID("8f1c4c56-0d0e-4f5b-9a57-2c1f7f1d0a04"),
                "Research skills",
                {"skills": [{"name": "research", "description": "Research a question", "instructions": "Cite."}]},
            ),
        )
    )
    context_source = stable_ids(context_baseline()["data"])
    context_output = context_outputs(context_source)[0]
    context = ContextBinding(
        flow_id="context-flow",
        node_id=context_output["node_id"],
        output_name=context_output["output_name"],
        revision=flow_revision(context_source),
    )
    return {
        "value": (base, apply_project_config(base, get_project_type("agent-harness"), {"n_messages": 42}).data),
        "tool_added": (base, with_tool),
        "tool_removed": (with_tool, compose_tools(with_tool, **ids, targets=[])),
        "tool_pack_added": (
            base,
            compose_tools(base, **ids, targets=[{**tool, "tool_pack": pack_binding.model_dump(mode="json")}]),
        ),
        "hook_bound": (base, hooked),
        "hook_unbound": (hooked, compose_hooks(hooked, **ids, bindings=[])),
        "instructions_bound": (
            base,
            compose_instructions(
                base,
                **ids,
                target={"name": "Instructions", "data": instructions},
                binding=instructions_binding,
            ),
        ),
        "skills_bound": (base, compose_skills(base, **ids, skills=skills)),
        "slot_bound": (base, CONTEXT_MANAGER.compose_binding(base, **ids, binding=context)),
    }


EDITED_ON_CANVAS = {"system_prompt"}


LABELS = ("info", "display_name", "placeholder")


def blank_revisions(value) -> None:
    if isinstance(value, dict):
        for key in value:
            if key in {"revision", "applied_revision"}:
                value[key] = ""
            else:
                blank_revisions(value[key])
    elif isinstance(value, list):
        for item in value:
            blank_revisions(item)


def strip_source_labels_and_revisions(graph: dict) -> dict:
    graph = deepcopy(graph)
    for node in graph["nodes"]:
        component = node["data"]["node"]
        if code := component["template"].get("code"):
            code["value"] = ""
        for port in [*component["template"].values(), *component.get("outputs", [])]:
            if isinstance(port, dict):
                for key in LABELS:
                    port.pop(key, None)
        blank_revisions({key: value for key, value in node["data"].items() if key != "node"})
    return graph


def trim_unchanged_fields(before: dict, after: dict) -> None:
    connected_inputs = {
        (edge["target"], edge["data"]["targetHandle"]["fieldName"]) for edge in before["edges"] + after["edges"]
    }
    old = {node["id"]: node for node in before["nodes"]}
    for node in after["nodes"]:
        if node["id"] not in old:
            continue
        was, now = old[node["id"]]["data"]["node"], node["data"]["node"]
        for key in was["template"].keys() & now["template"].keys():
            if (
                (node["id"], key) not in connected_inputs
                and key not in EDITED_ON_CANVAS
                and was["template"][key] == now["template"][key]
            ):
                del was["template"][key], now["template"][key]
        for key in (was.keys() & now.keys()) - {"template"}:
            if was[key] == now[key]:
                del was[key], now[key]


def test_the_frontend_fixture_matches_what_compose_writes():
    produced = {}
    for kind, (before, after) in composed_pairs().items():
        whole = graph_change(before, after).model_dump(mode="json")
        before_view = strip_source_labels_and_revisions(before)
        after_view = strip_source_labels_and_revisions(after)
        change = graph_change(before_view, after_view).model_dump(mode="json")
        assert {node_id: [(op["op"], op["path"]) for op in ops] for node_id, ops in change["node_values"].items()} == {
            node_id: [(op["op"], op["path"]) for op in ops] for node_id, ops in whole["node_values"].items()
        }
        assert [n["id"] for n in change["nodes_added"]] == [n["id"] for n in whole["nodes_added"]]
        assert (change["nodes_removed"], change["edges_added"], change["edges_removed"]) == (
            whole["nodes_removed"],
            whole["edges_added"],
            whole["edges_removed"],
        )
        trim_unchanged_fields(before_view, after_view)
        produced[kind] = {"before": before_view, "after": after_view, "change": change}
    produced = stable_ids(produced)
    assert set(produced) == set(KINDS)
    if os.environ.get("UPDATE_FIXTURES") == "1":
        FIXTURE.write_text(json.dumps(produced, indent=2) + "\n", encoding="utf-8")
    assert produced == json.loads(FIXTURE.read_text(encoding="utf-8")), (
        "flow-rewrites.json is stale. Rewrite it with UPDATE_FIXTURES=1."
    )
    for entry in produced.values():
        assert graph_change(entry["before"], entry["after"]).model_dump(mode="json") == entry["change"]
        assert apply_change(entry["before"], entry["change"]) == by_id(entry["after"])
