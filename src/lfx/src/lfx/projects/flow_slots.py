"""The executable project binding shapes, shared by saves, discovery, and archives."""

import json
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from lfx.base.agents.hooks import HookBinding
from lfx.projects.bindings import FlowBinding, flow_revision
from lfx.projects.builtin_slots import BINDING_SLOTS, HARNESS_BINDING_SLOTS
from lfx.projects.compaction import CompactionBinding
from lfx.projects.context import ContextBinding
from lfx.projects.permissions import PermissionBinding
from lfx.projects.registry import all_project_types, get_slot
from lfx.projects.schema import Cardinality, ProjectTypeDefinition, SlotDefinition

BINDING_LABELS = {name: slot.binding_label for name, slot in HARNESS_BINDING_SLOTS.items()}


def runtime_binding_fields():
    return {
        name: (
            slot.agent_input_name,
            slot.origin_key,
            slot.origin_binding_key,
            [] if slot.cardinality == Cardinality.MULTI else None,
        )
        for name, slot in HARNESS_BINDING_SLOTS.items()
        if slot.origin_key
    }


def harness_binding_inputs() -> set[str]:
    """The Agent inputs that only a harness save writes, across every registered project type.

    The save writes the input of each slot with an ``origin_key``, the test ``runtime_binding_fields`` uses
    for builtin slots only. Plugin types register their fields here. Instructions have no ``origin_key``
    and stay ordinary Agent text.
    """
    return {
        field.slot_definition.agent_input_name
        for project_type in all_project_types()
        for field in project_type.fields
        if field.supports_flow_binding and field.slot_definition is not None and field.slot_definition.origin_key
    } | {"skill_bindings"}


class ProjectFlowBindings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    system_prompt: FlowBinding | None = None
    hooks: list[HookBinding] = Field(default_factory=list)
    context_strategy: ContextBinding | None = None
    compaction: CompactionBinding | None = None
    tool_policy: PermissionBinding | None = None
    # Configurations recorded before the loop slot hash without it, so their revisions stay valid.
    agentic_loop: FlowBinding | None = Field(default=None, exclude_if=lambda value: value is None)

    def entries(self) -> list[tuple[str, FlowBinding]]:
        return (
            ([("system_prompt", self.system_prompt)] if self.system_prompt else [])
            + [("hooks", binding) for binding in self.hooks]
            + ([("context_strategy", self.context_strategy)] if self.context_strategy else [])
            + ([("compaction", self.compaction)] if self.compaction else [])
            + ([("tool_policy", self.tool_policy)] if self.tool_policy else [])
            + ([("agentic_loop", self.agentic_loop)] if self.agentic_loop else [])
        )


def binding_problems(exc: ValidationError, root: str = "flow_bindings") -> str:
    """Each validation error's location under ``root`` and its message, never the input value."""
    causes = []
    for error in exc.errors(include_input=False):
        location = ".".join([root, *map(str, error["loc"])])
        causes.append(f"{location}: {error['msg'].removeprefix('Value error, ')}")
    return "; ".join(causes)


OUTPUT_KEYS = ("flow_id", "node_id", "output_name")


def binding_entries(flow_bindings: dict, field_name: str) -> list[dict]:
    """The bindings ``flow_bindings`` holds for ``field_name``: a multi-flow slot's list, or a single slot's one."""
    current = flow_bindings.get(field_name)
    if not current:
        return []
    return list(current) if isinstance(current, list) else [current]


def bind_flow_output(
    flow_bindings: dict,
    field_name: str,
    candidate: dict,
    options: dict | None = None,
    *,
    live_outputs: set[tuple[str, str, str]],
) -> dict:
    """Return ``flow_bindings`` with ``candidate``, a ``flow-outputs`` row, bound to ``field_name``.

    ``live_outputs`` holds the ``(flow_id, node_id, output_name)`` of every current candidate. A binding matches
    when it has the candidate's output, or the same flow and output name on a node that is no longer live, as
    after ``update_flow_from_spec``. Without ``options`` (None or empty), every match takes the candidate's
    revision and keeps its settings. With ``options``, a match must also have the same ``identity_fields``, such
    as a hook's event, and takes the new settings; a list field appends the binding when nothing matches.
    Raises ``ValueError`` naming each cause and the settings ``options`` takes.
    """
    slot = HARNESS_BINDING_SLOTS.get(field_name)
    if slot is None:
        msg = f"{field_name!r} is not a flow binding field. Choose one of {sorted(HARNESS_BINDING_SLOTS)}."
        raise ValueError(msg)
    model = slot.binding_contract()[0]
    many = slot.cardinality is Cardinality.MULTI
    options = options or None  # Some MCP clients send {} for an unset object.
    binding = {key: value for key, value in candidate.items() if key in model.model_fields}
    entries = binding_entries(flow_bindings, field_name)
    new = binding if options is None else {**options, **binding}
    identity = () if options is None else model.identity_fields

    output = tuple(new[key] for key in OUTPUT_KEYS)

    def matches(entry: dict) -> bool:
        entry_output = tuple(entry.get(key) for key in OUTPUT_KEYS)
        # Rebuilding a flow from a spec gives every node a new id, so an output that is gone matches by its flow
        # and output name.
        same_name = entry.get("flow_id") == new["flow_id"] and entry.get("output_name") == new["output_name"]
        same_output = entry_output == output or (same_name and entry_output not in live_outputs)
        return same_output and all(entry.get(key) == new.get(key) for key in identity)

    matched = [entry for entry in entries if matches(entry)]

    def rebound(entry: dict) -> dict:
        settings = {key: value for key, value in entry.items() if key not in FlowBinding.model_fields}
        if options is not None:
            # Options replace the settings, but the entry keeps its place in the run order.
            settings = {key: value for key, value in settings.items() if key == "priority"}
        return {**settings, **new}

    if matched:
        entries = [rebound(entry) if entry in matched else entry for entry in entries]
    elif many:
        if "priority" in model.model_fields and "priority" not in new:
            # Same cap and step as the harness page, so an appended hook runs last.
            new = {**new, "priority": min(10000, max([0, *(entry.get("priority", 0) for entry in entries)]) + 1)}
        entries = [*entries, new]
    else:
        entries = [new]
    updated = {**flow_bindings, field_name: entries if many else entries[0]}
    try:
        ProjectFlowBindings.model_validate(updated)
    except ValidationError as exc:
        option_names = [key for key in model.model_fields if key not in FlowBinding.model_fields]
        hint = f"Pass its settings in options: {', '.join(option_names)}." if option_names else "It takes no options."
        msg = f"Cannot bind {field_name}. {hint} {binding_problems(exc)}"
        raise ValueError(msg) from exc
    return updated


def binding_slot(field_name: str, project_type: ProjectTypeDefinition | None = None) -> SlotDefinition:
    if project_type is None:
        slot = BINDING_SLOTS.get(field_name)
    else:
        slot = next(
            (
                field.slot_definition
                for field in project_type.fields
                if field.name == field_name and field.supports_flow_binding
            ),
            None,
        )
    if slot is None:
        msg = "This field does not yet support flow bindings."
        raise ValueError(msg)
    return slot


def binding_outputs(field_name: str, data: dict, *, project_type: ProjectTypeDefinition | None = None) -> list[dict]:
    return binding_slot(field_name, project_type).binding_outputs(data)


def validate_project_binding(field_name: str, data: dict, binding: FlowBinding) -> None:
    binding_slot(field_name).validate_binding(data, binding)


@dataclass(frozen=True)
class HarnessContract:
    """What a slot flow's ``harness_contract`` stamp says: the slot it fills and the project field that binds it."""

    slot: SlotDefinition
    field_name: str


def harness_contract(data: dict) -> HarnessContract | None:
    """The flow's stamp, or None when it has none, names no registered slot, or names no field."""
    stamp = data.get("harness_contract")
    if not isinstance(stamp, dict) or not isinstance(stamp.get("field_name"), str) or not stamp["field_name"]:
        return None
    try:
        return HarnessContract(get_slot(stamp.get("slot")), stamp["field_name"])
    except (TypeError, ValueError):  # Saved flow data can name anything, even an unhashable value.
        return None


def _runtime_values(node_data: dict) -> dict:
    template = node_data.get("node", {}).get("template", {})
    values = {}
    for field_name, (input_name, _, _, empty) in runtime_binding_fields().items():
        raw = template.get(input_name, {}).get("value")
        if raw is None or raw == "":
            raw = json.dumps(empty)
        if empty is None and isinstance(raw, str) and not raw.strip():
            raw = "null"
        value = json.loads(raw)
        values[field_name] = None if empty is None and value == {} else value
    return values


def flow_runtime_bindings(data: dict) -> list[tuple[str, FlowBinding]]:
    """Read embedded Agent references without importing saved component code."""
    return [
        entry
        for node in data.get("nodes", [])
        if node.get("data", {}).get("type") == "Agent"
        for entry in ProjectFlowBindings.model_validate(_runtime_values(node["data"])).entries()
    ]


def remap_runtime_bindings(
    flows: dict[str, dict], id_map: dict[str, str], project_id: str, *, flow_names: dict[str, str] | None = None
) -> None:
    """Remap all runtime contracts children first, after ordinary Run Flow links.

    A flow can contain Context, Compaction, Permission, Hook, and Loop references. One traversal ensures that each
    parent revision includes all child changes, independent of contract or archive order.
    Callers must validate original reviewed definitions before this mutates imported flows.
    """
    visited = set()
    original_ids = {new: old for old, new in id_map.items()}

    def visit(flow_id, active):
        if flow_id in active:
            msg = "The imported harness flows contain a recursive reference."
            raise ValueError(msg)
        if flow_id in visited:
            return
        data = flows[flow_id]

        def remap_dependencies(dependencies):
            from lfx.projects.bindings import BoundFlowDependency

            updated = []
            for item in dependencies:
                dependency = BoundFlowDependency.model_validate(item)
                target = dependency.flow_id
                visit(target, active | {flow_id})
                updated.append(
                    dependency.model_copy(
                        update={
                            "flow_id": id_map[target],
                            "name": (flow_names or {}).get(target, dependency.name),
                            "revision": flow_revision(flows[target]),
                            "version_id": None,
                        }
                    )
                )
            return updated

        def remap(field_name, value):
            bindings = ProjectFlowBindings.model_validate({field_name: value}).entries()
            updated = []
            for _, binding in bindings:
                target = binding.flow_id
                if target not in id_map:
                    msg = "An imported harness binding must reference a flow in the archive."
                    raise ValueError(msg)
                visit(target, active | {flow_id})
                updated.append(
                    binding.model_copy(
                        update={
                            "flow_id": id_map[target],
                            "revision": flow_revision(flows[target]),
                            "version_id": None,
                            **(
                                {"dependencies": remap_dependencies(binding.dependencies)}
                                if binding.dependencies
                                else {}
                            ),
                        }
                    ).model_dump()
                )
            return updated if isinstance(value, list) else updated[0] if updated else None

        for node in data.get("nodes", []):
            node_data = node.get("data", {})
            if node_data.get("type") in {"RunFlow", "SubFlow"}:
                template = node_data.get("node", {}).get("template", {})
                selected = template.get("flow_id_selected", {}).get("value")
                if selected in original_ids:
                    target = original_ids[selected]
                    visit(target, active | {flow_id})
                    tool_origin = node_data.get("_harness_tool") or {}
                    if tool_origin.get("local_tool"):
                        from lfx.projects.local_tools import LocalToolBinding

                        local = LocalToolBinding.model_validate(tool_origin["local_tool"])
                        local.flow_id = id_map[target]
                        local.name = (flow_names or {}).get(target, local.name)
                        local.revision = flow_revision(flows[target])
                        local.version_id = None
                        local.dependencies = remap_dependencies(local.dependencies)
                        tool_origin["local_tool"] = local.model_dump(mode="json")
                    instruction = node_data.get("_harness_binding")
                    if isinstance(instruction, dict):
                        instruction["revision"] = flow_revision(flows[target])
                        instruction["version_id"] = None
                        if instruction.get("dependencies"):
                            instruction["dependencies"] = [
                                item.model_dump() for item in remap_dependencies(instruction["dependencies"])
                            ]
            if node_data.get("type") != "Agent":
                continue
            values = _runtime_values(node_data)
            for field_name, (input_name, origin_name, origin_key, _) in runtime_binding_fields().items():
                if values[field_name]:
                    node_data["node"]["template"][input_name]["value"] = json.dumps(
                        remap(field_name, values[field_name])
                    )
                origin = node_data.get(origin_name)
                if isinstance(origin, dict):
                    origin["project_id"] = project_id
                    origin[origin_key] = remap(field_name, origin[origin_key])
        visited.add(flow_id)

    for flow_id in flows:
        visit(flow_id, set())
