"""Validate and compose an Instructions flow without executing stored component code."""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from typing import ClassVar

from pydantic import BaseModel, ConfigDict, Field, model_serializer

BINDING_ORIGIN = "_harness_binding"


class FlowSourceChangedError(ValueError):
    """A reviewed root or nested definition changed; explicit review is required."""


class BoundFlowDependency(BaseModel):
    """A reviewed nested definition, with its server-assigned executable version."""

    model_config = ConfigDict(extra="forbid", strict=True)

    flow_id: str = Field(min_length=1)
    name: str
    description: str = ""
    revision: str = Field(min_length=1)
    version_id: str | None = None

    @model_serializer(mode="wrap")
    def serialize_model(self, handler):
        value = handler(self)
        if self.version_id is None:
            value.pop("version_id", None)
        return value

    def definition(self) -> dict:
        return self.model_dump(exclude={"version_id"})


class FlowBinding(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    # Settings that make two bindings of one output distinct, such as a hook's event.
    identity_fields: ClassVar[tuple[str, ...]] = ()

    flow_id: str = Field(min_length=1)
    node_id: str = Field(min_length=1)
    output_name: str = Field(min_length=1)
    revision: str = Field(min_length=1)
    version_id: str | None = None
    dependencies: list[BoundFlowDependency] = Field(default_factory=list)

    @model_serializer(mode="wrap")
    def serialize_model(self, handler):
        value = handler(self)
        # Existing flat bindings must keep their serialized shape and graph revision.
        if not self.dependencies:
            value.pop("dependencies", None)
        return value


def compose_single_binding(
    data: dict,
    *,
    project_id: str,
    agent_id: str,
    binding: BaseModel | None,
    input_name: str,
    origin_name: str,
    label: str,
) -> dict:
    """Reconcile a runtime reference only while it matches the project's last write."""
    updated = deepcopy(data)
    node_data = next(node for node in updated["nodes"] if node["id"] == agent_id)["data"]
    origin = node_data.get(origin_name)
    owned = isinstance(origin, dict) and origin.get("project_id") == project_id
    if binding is None and not owned:
        return data
    entry = node_data["node"]["template"].get(input_name)
    if not isinstance(entry, dict):
        msg = f"Update the Agent component on its canvas before configuring a {label.lower()} flow."
        raise TypeError(msg)
    value = entry.get("value")
    if value is None:
        value = "null"
    if not isinstance(value, str):
        msg = f"The canvas {label.lower()} binding must contain JSON text."
        raise TypeError(msg)
    current = json.loads(value) if value.strip() not in {"", "null", "{}"} else None
    baseline = origin.get("binding") if owned else None
    connected = any(
        edge.get("target") == agent_id and edge.get("data", {}).get("targetHandle", {}).get("fieldName") == input_name
        for edge in data.get("edges", [])
    )
    if current != baseline or connected or (origin and not owned):
        msg = (
            f"{label} has independent canvas edits. "
            f"Restore the saved {label.lower()} configuration before changing its binding."
        )
        raise ValueError(msg)
    value = binding.model_dump(mode="json") if binding else None
    entry["value"] = json.dumps(value) if binding else ""
    entry["override_skip"] = True
    if binding:
        node_data[origin_name] = {"project_id": project_id, "binding": value}
    else:
        node_data.pop(origin_name, None)
    return updated


def flow_revision(data: dict) -> str:
    """Identify the saved definition, ignoring canvas selection and positioning."""
    definition = {
        "nodes": [{"id": node["id"], "data": node.get("data", {})} for node in data.get("nodes", [])],
        "edges": data.get("edges", []),
    }
    return hashlib.sha256(json.dumps(definition, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def instruction_outputs(data: dict) -> list[dict]:
    """Eligible declared terminals. Graph parsing is deliberately component-free."""
    return contract_outputs(data, {"Message", "str", "Text"}, require_output_component=False)


def validate_instruction_result(value):
    """Validate the actual text carrier while preserving its type on the flow edge."""
    from lfx.schema.message import Message

    text = value.text if isinstance(value, Message) else value
    if not isinstance(text, str) or not text.strip():
        msg = "The bound Instructions flow did not return non-empty text."
        raise ValueError(msg)
    return value


def check_required_inputs(data: dict) -> None:
    """Raise when a node leaves a required input without a value or an edge. Loads no component code."""
    connected = {
        (edge.get("target"), edge.get("data", {}).get("targetHandle", {}).get("fieldName"))
        for edge in data.get("edges", [])
    }
    for node in data.get("nodes", []):
        for name, entry in node.get("data", {}).get("node", {}).get("template", {}).items():
            if not isinstance(entry, dict) or name in {"code", "_type"}:
                continue
            value = entry.get("value")
            missing = value in (None, "", []) or (isinstance(value, str) and not value.strip())
            if entry.get("required") and missing and (node["id"], name) not in connected:
                display_name = node.get("data", {}).get("node", {}).get("display_name", node["id"])
                msg = f"Configure {display_name}: {entry.get('display_name', name)}."
                raise ValueError(msg)


def contract_outputs(data: dict, output_types: set[str], *, require_output_component: bool = True) -> list[dict]:
    """Inspect declared terminal types and configured inputs without loading component code."""
    from lfx.graph.graph.base import Graph

    graph = Graph.from_payload(deepcopy(data), instantiate_components=False, emit_extension_events=False)
    check_required_inputs(data)
    choices = []
    for vertex in graph.vertices:
        if (require_output_component and not vertex.is_output) or graph.successor_map.get(vertex.id):
            continue
        choices.extend(
            {
                "node_id": vertex.id,
                "output_name": output["name"],
                "display_name": f"{vertex.display_name} · {output.get('display_name', output['name'])}",
            }
            for output in vertex.outputs
            if output.get("types") and set(output["types"]) <= output_types
        )
    return choices


def validate_instruction_binding(data: dict, binding: FlowBinding) -> None:
    choices = instruction_outputs(data)
    if not any(
        choice["node_id"] == binding.node_id and choice["output_name"] == binding.output_name for choice in choices
    ):
        msg = "The selected Instructions output is missing or no longer produces text. Choose a compatible output."
        raise ValueError(msg)
    if flow_revision(data) != binding.revision:
        msg = "The Instructions flow has changed. Review it and update the binding on the harness before running."
        raise ValueError(msg)


def reject_recursive_binding(flows: list[dict], target_id: str, agent_id: str) -> None:
    """Reject any local invocation cycle reachable from the selected flow."""
    by_id = {flow["id"]: flow for flow in flows}
    by_name: dict[str, list[str]] = {}
    for flow in flows:
        by_name.setdefault(flow["name"], []).append(flow["id"])
    visited: set[str] = set()

    def visit(flow_id: str, active: set[str]) -> None:
        if flow_id == agent_id or flow_id in active:
            msg = "The bound flow contains a recursive flow reference."
            raise ValueError(msg)
        if flow_id in visited or flow_id not in by_id:
            return
        active = active | {flow_id}
        for node in (by_id[flow_id].get("data") or {}).get("nodes", []):
            data = node.get("data", {})
            template = data.get("node", {}).get("template", {})
            if data.get("type") == "Agent":
                from lfx.projects.flow_slots import flow_runtime_bindings

                for _, binding in flow_runtime_bindings({"nodes": [node]}):
                    visit(binding.flow_id, active)
            if data.get("type") not in {"RunFlow", "SubFlow"}:
                continue
            selected_id = template.get("flow_id_selected", {}).get("value")
            selected_name = template.get("flow_name_selected", template.get("flow_name", {})).get("value")
            for target in [selected_id] if selected_id else by_name.get(selected_name, []):
                visit(target, active)
        visited.add(flow_id)

    visit(target_id, set())


def compose_instructions(
    data: dict, *, project_id: str, agent_id: str, target: dict | None, binding: FlowBinding | None
) -> dict:
    """Reconcile one generated connection. Never replace a user's existing prompt edge."""
    from lfx.components.flow_controls.run_flow import RunFlowComponent
    from lfx.graph.flow_builder import add_component, add_connection, remove_component
    from lfx.graph.graph.base import Graph
    from lfx.schema.dotdict import dotdict

    flow = {"data": deepcopy(data)}
    existing = []
    for node in list(flow["data"]["nodes"]):
        origin = node.get("data", {}).get(BINDING_ORIGIN)
        if (
            isinstance(origin, dict)
            and origin.get("project_id") == project_id
            and origin.get("field_name") == "system_prompt"
        ):
            existing.append(node)
    incoming = [
        edge
        for edge in data.get("edges", [])
        if edge.get("target") == agent_id
        and edge.get("data", {}).get("targetHandle", {}).get("fieldName") == "system_prompt"
    ]
    generated_ids = {node["id"] for node in existing}
    if any(
        (edge.get("source") in generated_ids and edge not in incoming) or edge.get("target") in generated_ids
        for edge in data.get("edges", [])
    ):
        msg = "The Instructions node has custom canvas connections. Disconnect them before changing the binding."
        raise ValueError(msg)
    if binding is not None and any(edge.get("source") not in generated_ids for edge in incoming):
        msg = "Instructions already has a canvas connection. Remove that connection before binding a flow."
        raise ValueError(msg)
    origin = {"project_id": project_id, "field_name": "system_prompt", **binding.model_dump()} if binding else None
    if binding is not None and len(existing) == 1 and existing[0]["data"].get(BINDING_ORIGIN) == origin:
        template = existing[0]["data"]["node"]["template"]
        if (
            len(incoming) != 1
            or incoming[0].get("source") != existing[0]["id"]
            or incoming[0].get("data", {}).get("sourceHandle", {}).get("name")
            != f"{binding.node_id}~{binding.output_name}"
            or template.get("flow_id_selected", {}).get("value") != binding.flow_id
        ):
            msg = "The Instructions connection was edited on the canvas. Remove the binding before replacing it."
            raise ValueError(msg)
        return flow["data"]
    for node in existing:
        remove_component(flow, node["id"])
    if binding is None or target is None:
        return flow["data"]

    graph = Graph.from_payload(deepcopy(target["data"]), instantiate_components=False, emit_extension_events=False)
    component = RunFlowComponent()
    node = component.to_frontend_node()["data"]["node"]
    template = dotdict(node["template"])
    # Instructions flows run with their own configured inputs, not stale exposed input copies.
    template["flow_name_selected"].update(value=target["name"], options=[target["name"]])
    template["flow_id_selected"]["value"] = binding.flow_id
    template["cache_flow"]["value"] = False
    node["template"] = dict(template)
    node["outputs"] = [
        out.model_dump()
        for out in component._format_flow_outputs(  # noqa: SLF001
            graph, selected_output=(binding.node_id, binding.output_name)
        )
    ]
    node["description"] = "Builds the agent's instructions from the selected flow."
    registry = {"RunFlow": json.loads(json.dumps(node))}
    added = add_component(flow, "RunFlow", registry)
    generated = flow["data"]["nodes"][-1]
    generated["data"][BINDING_ORIGIN] = origin
    agent = next(node for node in flow["data"]["nodes"] if node["id"] == agent_id)
    agent["data"]["node"]["template"]["system_prompt"]["input_types"] = ["Message", "Text"]
    position = agent.get("position", {})
    generated["position"] = (
        existing[0].get("position", {})
        if existing
        else {"x": position.get("x", 0) - 450, "y": position.get("y", 0) - 300}
    )
    add_connection(flow, added["id"], f"{binding.node_id}~{binding.output_name}", agent_id, "system_prompt")
    return flow["data"]
