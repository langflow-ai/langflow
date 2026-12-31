"""User-reviewable edit proposals (JSON-Patch-validated, no auto-apply).

``ProposeFieldEdit`` is the only tool here today: it validates a field-value
change against the working flow with a JSON-Patch dry run and emits an
``edit_field`` event so the frontend can render a Continue/Dismiss card.
Nothing is applied to the canvas until the user accepts.
"""

from __future__ import annotations

import copy
import uuid

import jsonpatch

from lfx.custom import Component
from lfx.graph.flow_builder.component import configure_component, prepare_prompt_inputs, validate_router_mode_update
from lfx.io import MessageTextInput, Output
from lfx.schema import Data
from lfx.services.model_provider_policy import ModelProviderPolicyError

from ._state import (
    _emit,
    _find_node,
    _readable_preview,
    emit_tool_start,
    get_working_flow,
    should_apply_edits_live,
)


def emit_field_edit_proposal(
    flow: dict,
    component_id: str,
    field_name: str,
    new_value: object,
    *,
    prompt_inputs: dict | None = None,
    use_double_brackets: bool | None = None,
) -> bool:
    """Emit a reviewable ``edit_field`` event for one field — the configure→propose bridge.

    Produces the SAME ``edit_field`` payload shape as ``ProposeFieldEdit`` (id,
    component_id, component_type, field, old_value, new_value, description, JSON
    Patch) so the frontend carousel renders it identically. Returns True when a
    proposal was emitted; False when the node/field could not be resolved, so
    the caller can fall back to a direct apply.
    """
    node = _find_node(flow, component_id)
    if node is None:
        return False
    template = node.get("data", {}).get("node", {}).get("template", {})
    if field_name not in template or not isinstance(template.get(field_name), dict):
        return False
    old_value = template[field_name].get("value")

    node_idx = None
    for i, n in enumerate(flow.get("data", {}).get("nodes", [])):
        nid = n.get("data", {}).get("id", n.get("id", ""))
        if nid == component_id:
            node_idx = i
            break
    if node_idx is None:
        return False

    path = f"/data/nodes/{node_idx}/data/node/template/{field_name}/value"
    patch_ops = [{"op": "replace", "path": path, "value": new_value}]
    component_type = node.get("data", {}).get("type", "?")
    extra = {}
    if prompt_inputs is not None:
        extra["prompt_inputs"] = prompt_inputs
        if use_double_brackets is not None:
            extra["use_double_brackets"] = use_double_brackets
    _emit(
        "edit_field",
        id=str(uuid.uuid4())[:8],
        component_id=component_id,
        component_type=component_type,
        field=field_name,
        old_value=old_value,
        new_value=new_value,
        description=f'Set {field_name} to "{_readable_preview(new_value)}" on {component_type}',
        patch=patch_ops,
        **extra,
    )
    return True


class ProposeFieldEdit(Component):
    display_name = "Propose Field Edit"
    description = "Propose a field value change on a component. Validates and generates a reviewable patch."
    icon = "Pencil"
    name = "ProposeFieldEdit"

    inputs = [
        MessageTextInput(
            name="component_id",
            display_name="Component ID",
            info="Full component ID (e.g. 'OpenAIModel-x3Y4z').",
            required=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="field_name",
            display_name="Field Name",
            info="The field to change (e.g. 'model_name', 'temperature').",
            required=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="new_value",
            display_name="New Value",
            info="The new value to set.",
            required=True,
            tool_mode=True,
        ),
    ]

    outputs = [
        Output(name="result", display_name="Result", method="propose_field_edit"),
    ]

    def propose_field_edit(self) -> Data:
        emit_tool_start("propose_field_edit", component_id=self.component_id, field=self.field_name)
        flow = get_working_flow()
        if flow is None:
            return Data(data={"error": "No flow loaded. Cannot propose edits on an empty canvas."})

        # 1. Find the node
        node = _find_node(flow, self.component_id)
        if node is None:
            available = [n.get("data", {}).get("id", "") for n in flow.get("data", {}).get("nodes", [])]
            return Data(
                data={
                    "error": f"Component '{self.component_id}' not found. Available: {available}",
                }
            )

        # 2. Validate field exists
        template = node.get("data", {}).get("node", {}).get("template", {})
        if self.field_name not in template or not isinstance(template.get(self.field_name), dict):
            available = [k for k, v in template.items() if isinstance(v, dict) and k not in ("code", "_type")]
            return Data(
                data={
                    "error": f"Field '{self.field_name}' not found on '{self.component_id}'. Available: {available}",
                }
            )

        # This tool is an alternate configuration path: the UI may apply its
        # emitted patch after approval, while headless callers apply it below.
        # Gate the prospective value before either mutation can escape.
        from .mutate_tools import _model_providers_in_params, _require_allowed_model_providers

        try:
            _require_allowed_model_providers(
                _model_providers_in_params(flow, self.component_id, {self.field_name: self.new_value})
            )
            params = {self.field_name: self.new_value}
            prompt_inputs = prepare_prompt_inputs(flow, node, params)
            if node["data"].get("type") == "SmartRouter":
                validate_router_mode_update(template, {self.field_name: self.new_value})
        except (ModelProviderPolicyError, ValueError) as exc:
            return Data(data={"error": str(exc)})

        # 3. Read old value
        old_value = template[self.field_name].get("value")

        # 4. Resolve node index
        node_idx = None
        for i, n in enumerate(flow.get("data", {}).get("nodes", [])):
            nid = n.get("data", {}).get("id", n.get("id", ""))
            if nid == self.component_id:
                node_idx = i
                break

        if node_idx is None:
            return Data(data={"error": f"Could not resolve index for '{self.component_id}'"})

        # 5. Build JSON Patch
        path = f"/data/nodes/{node_idx}/data/node/template/{self.field_name}/value"
        patch_ops = [{"op": "replace", "path": path, "value": self.new_value}]

        # 6. Dry run -- apply to a copy
        try:
            patch = jsonpatch.JsonPatch(patch_ops)
            patched = patch.apply(copy.deepcopy(flow))
            # Verify the value actually changed
            patched_node = patched["data"]["nodes"][node_idx]
            patched_val = patched_node["data"]["node"]["template"][self.field_name]["value"]
            if patched_val != self.new_value:
                return Data(data={"error": "Patch dry run: value did not change as expected"})
        except (jsonpatch.JsonPatchException, KeyError, IndexError) as e:
            return Data(data={"error": f"Patch validation failed: {e}"})

        # 7. Emit flow_action event
        component_type = node.get("data", {}).get("type", "?")
        action_id = str(uuid.uuid4())[:8]
        _emit(
            "edit_field",
            id=action_id,
            component_id=self.component_id,
            component_type=component_type,
            field=self.field_name,
            old_value=old_value,
            new_value=self.new_value,
            description=f'Set {self.field_name} to "{_readable_preview(self.new_value)}" on {component_type}',
            patch=patch_ops,
            **({"prompt_inputs": prompt_inputs} if prompt_inputs is not None else {}),
        )

        preview = _readable_preview(self.new_value)
        # Headless callers have no review UI; apply live and narrate as done so the
        # assistant never claims a pending-approval step that cannot happen (#13641).
        if should_apply_edits_live():
            if prompt_inputs is not None:
                configure_component(flow, self.component_id, params)
            else:
                template[self.field_name]["value"] = self.new_value
            return Data(data={"text": f'Set {self.field_name} = "{preview}" on {component_type}'})

        text = f'Proposed: set {self.field_name} = "{preview}" on {component_type} (pending user approval)'
        return Data(data={"text": text})
