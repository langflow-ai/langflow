"""Component operations: add, remove, configure, list components in flows.

Pure functions that operate on flow dicts. The component registry is passed
as a parameter (dict mapping component_type -> template_dict), not loaded
from global state.

All functions are pure — no I/O, no network, no global state.
"""

from __future__ import annotations

import copy
import json
import math
import secrets
import string
from numbers import Real
from typing import Any

import yaml

from lfx.field_typing.conditional_options import resolve_conditional_options
from lfx.graph.edge.base import TYPE_MIGRATIONS
from lfx.graph.flow_builder._utils import node_id as _node_id

# Canvas type for user-authored code components. The frontend resolves this in
# its global template list and exempts it from the "Update available" check
# (componentsToIgnoreUpdate). User overlay entries are keyed by class name in
# the registry so the agent can reference them, but their canvas node must wear
# this type or the frontend flags them as a missing/outdated component.
CUSTOM_COMPONENT_CANVAS_TYPE = "CustomComponent"
FLOW_BUILDER_REGISTRY_TYPE_KEY = "_flow_builder_registry_type"
FLOW_BUILDER_UNTRUSTED_CUSTOM_KEY = "_flow_builder_untrusted_custom"


def _generate_id(component_type: str) -> str:
    """Generate a component ID like 'ChatInput-a1B2c'."""
    suffix = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(5))
    return f"{component_type}-{suffix}"


def _normalize_outputs(node_data: dict) -> None:
    """Backfill required Output fields the bundled registry sometimes omits.

    The local registry index (``_assets/component_index.json``) was built from
    component definitions that didn't always serialize every Output field.
    Downstream consumers — the canvas serializer, the ``/custom_component/update``
    endpoint, the LFX dataclass deserializer — expect the full 13-field Output
    shape (see ``lfx.template.field.base.Output``). Partial entries crash with
    ``string indices must be integers, not 'str'`` when a serializer tries to
    walk what it thinks is a dict but the deserializer left as a string.

    Fills the missing fields with the safe defaults real saved outputs use, so
    flows built via ``build_flow_from_spec`` load on the canvas without the
    "Error while updating the Component" toast.

    Idempotent.
    """
    outputs = node_data.get("outputs")
    if not isinstance(outputs, list):
        return
    for output in outputs:
        if not isinstance(output, dict):
            continue
        output.setdefault("hidden", False)
        output.setdefault("options", None)
        output.setdefault("required_inputs", None)


def _make_node(
    component_type: str,
    registry: dict[str, dict],
    component_id: str | None = None,
) -> dict:
    """Create a full node structure from the component registry.

    Args:
        component_type: The type name (e.g. "ChatInput").
        registry: Mapping of component_type -> template dict.
        component_id: Optional explicit ID; auto-generated if None.
    """
    cid = component_id or _generate_id(component_type)

    if component_type not in registry:
        available = ", ".join(sorted(registry.keys())[:20])
        msg = f"Unknown component: {component_type}. Available: {available}..."
        raise ValueError(msg)

    node_data = copy.deepcopy(registry[component_type])
    _normalize_outputs(node_data)

    # User-overlay (assistant-generated) entries are tagged ``custom``. Strip
    # the internal marker and label the canvas node as CustomComponent so the
    # frontend treats it like any user-authored component (no spurious
    # "Update available" badge). Built-ins keep their own type.
    is_custom = node_data.pop("custom", False) is True
    node_type = CUSTOM_COMPONENT_CANVAS_TYPE if is_custom else component_type
    data = {
        "id": cid,
        "type": node_type,
        "node": node_data,
        "showNode": True,
    }
    if is_custom:
        # Keep provenance outside the user-authored component template. The
        # canvas type must remain CustomComponent, but policy checks also need
        # the original registry key after this node is stored and revisited.
        data[FLOW_BUILDER_REGISTRY_TYPE_KEY] = component_type
        data[FLOW_BUILDER_UNTRUSTED_CUSTOM_KEY] = True

    return {
        "id": cid,
        "type": "genericNode",
        "position": {"x": 0, "y": 0},
        "selected": False,
        "data": data,
    }


def sync_dropdown_selected_outputs(flow: dict) -> None:
    """Pin dropdown-style source nodes to the output their edges actually use.

    A component whose outputs are a single-active dropdown (multiple outputs,
    none ``group_outputs``) renders one handle at a time. When a built node
    carries no ``selected_output``, the canvas auto-selects its FIRST output on
    mount, which clears the other outputs' ``selected`` flag and makes
    ``cleanEdges`` drop any edge wired from a non-first output (e.g. a loop
    feedback edge from ``TypeConverter.data_output``). Recording
    ``selected_output`` = the wired output stops that auto-flip so the edge
    survives and the node renders the correct handle. Only applied when every
    outgoing edge of the node uses the same output (no ambiguity). Idempotent.
    """
    edges = flow.get("data", {}).get("edges", [])
    used_outputs: dict[str, set[str]] = {}
    for edge in edges:
        source_id = edge.get("source")
        name = (edge.get("data") or {}).get("sourceHandle", {}).get("name")
        if source_id and name:
            used_outputs.setdefault(source_id, set()).add(name)

    for node in flow.get("data", {}).get("nodes", []):
        wired = used_outputs.get(_node_id(node))
        if not wired or len(wired) != 1:
            continue
        node_config = node.get("data", {}).get("node", {})
        outputs = node_config.get("outputs")
        if not isinstance(outputs, list):
            continue
        non_group = [o for o in outputs if isinstance(o, dict) and not o.get("group_outputs")]
        if len(non_group) <= 1:
            continue
        wired_name = next(iter(wired))
        if any(o.get("name") == wired_name for o in non_group):
            node["data"]["selected_output"] = wired_name
            _sync_output_type_tab(node_config, non_group, wired_name)


def _sync_output_type_tab(node_config: dict, outputs: list[dict], wired_name: str) -> None:
    """Align a node's ``output_type`` tab with its wired output.

    Components like TypeConverter rebuild ``outputs`` from the tab value on
    hydration (``update_outputs``), so a tab left on another type deletes the
    wired output and dangles its edges as soon as the flow reloads. Only
    overwrites when the current value clearly selects a different output;
    unknown values (e.g. spec-configured aliases) are left untouched.
    """
    tab = node_config.get("template", {}).get("output_type")
    if not isinstance(tab, dict) or tab.get("type") != "tab":
        return
    options = tab.get("options") or []
    wired = next((o for o in outputs if o.get("name") == wired_name), None)
    if wired is None:
        return
    match = next((opt for opt in options if opt in (wired.get("types") or [])), None)
    if match is None or tab.get("value") == match:
        return
    selects_other_output = any(
        tab.get("value") in (o.get("types") or []) for o in outputs if o.get("name") != wired_name
    )
    if selects_other_output:
        tab["value"] = match


def add_component(
    flow: dict,
    component_type: str,
    registry: dict[str, dict],
    component_id: str | None = None,
) -> dict:
    """Add a component to a flow with its full template from the registry.

    Returns dict with 'id' and 'display_name'.
    """
    node = _make_node(component_type, registry, component_id=component_id)
    flow["data"]["nodes"].append(node)
    return {"id": node["id"], "display_name": node["data"]["node"].get("display_name", component_type)}


def remove_component(flow: dict, component_id: str) -> None:
    """Remove a component and all its connections from a flow."""
    nodes = flow["data"]["nodes"]
    original_count = len(nodes)
    flow["data"]["nodes"] = [n for n in nodes if _node_id(n) != component_id]
    if len(flow["data"]["nodes"]) == original_count:
        msg = f"Component not found: {component_id}"
        raise ValueError(msg)

    edges = flow["data"]["edges"]
    flow["data"]["edges"] = [e for e in edges if e.get("source") != component_id and e.get("target") != component_id]


def _parse_serialized_model_text(text: str) -> dict | list | None:
    """Try JSON then YAML; return ``None`` when the input is a bare name.

    Only fires on text that looks structured (starts with ``{``, ``[``, or
    ``- ``, or contains an inline ``key: value`` pair) so a bare model name
    like ``"gpt-4o"`` is never silently transformed.
    """
    stripped = (text or "").strip()
    if not stripped:
        return None
    looks_structured = stripped.startswith(("{", "[", "- ")) or (": " in stripped and "\n" in stripped)
    if not looks_structured:
        return None
    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, (dict, list)):
            return parsed
    except json.JSONDecodeError:
        pass
    try:
        parsed = yaml.safe_load(stripped)
    except yaml.YAMLError:
        return None
    if isinstance(parsed, (dict, list)):
        return parsed
    return None


def _coerce_single_model_entry(item: Any) -> Any:
    """Unwrap a nested serialized spec stuffed into ``item['name']``.

    Pattern observed in QA: ``[{"name": "[{...JSON spec...}]", "provider":
    "Unknown"}]``. The outer wrapper is preserved by the catalog fallback,
    but the real provider/name is buried in the inner name string.
    """
    if not isinstance(item, dict):
        return item
    name = item.get("name")
    if not isinstance(name, str):
        return item
    parsed = _parse_serialized_model_text(name)
    if isinstance(parsed, list) and parsed and isinstance(parsed[0], dict):
        return parsed[0]
    if isinstance(parsed, dict):
        return parsed
    return item


def _coerce_model_value(value: Any) -> Any:
    """Normalize a model-field value to canonical ``list[dict]``.

    Accepts:
      - serialized JSON / YAML string of a list or dict
      - already-canonical ``list[dict]`` (each entry still checked for a
        nested serialized spec in ``name``)
      - a bare name string (left untouched so the catalog path runs)
    """
    if isinstance(value, list):
        return [_coerce_single_model_entry(item) for item in value]
    if isinstance(value, dict):
        return [_coerce_single_model_entry(value)]
    if isinstance(value, str):
        parsed = _parse_serialized_model_text(value)
        if isinstance(parsed, dict):
            return [_coerce_single_model_entry(parsed)]
        if isinstance(parsed, list):
            return [_coerce_single_model_entry(item) for item in parsed]
    return value


def _is_scalar_option_value(value: Any) -> bool:
    """Return whether a registry value can participate in direct option matching."""
    return value is None or isinstance(value, (str, int, float, bool))


# Field types whose ``options`` are scalar but whose value is structured
# (DurationInput: unit options, ``{"unit", "value"}`` value). Gated by type, not
# by the current value, so the decision cannot flip after a write.
_STRUCTURED_VALUE_TYPES = frozenset({"duration"})


def _validate_configured_value(field_name: str, field: dict[str, Any], value: Any, *, allow_zero: bool = False) -> None:
    """Validate closed options and numeric bounds before mutating a flow."""
    if value is None:
        return

    options = field.get("options")
    # Model selectors and sortable lists carry dict options and keep their
    # existing structured semantics; duration keeps its structured value.
    has_scalar_options = (
        isinstance(options, list)
        and all(_is_scalar_option_value(option) for option in options)
        and field.get("type") not in _STRUCTURED_VALUE_TYPES
    )
    # A list field with an options list (even an empty, open one such as an
    # action picker) always takes a list. Checked before the re-set shortcut so
    # an already malformed scalar cannot be re-affirmed.
    if has_scalar_options and field.get("list") and not isinstance(value, list):
        msg = f"Invalid value for parameter '{field_name}': {value!r}. Expected a list"
        raise ValueError(msg)

    if not field.get("conditional_options") and value == field.get("value"):
        # Re-setting what the field already holds is always acceptable, including
        # shipped defaults that sit outside their own range_spec (max_tokens=0).
        return

    has_direct_options = has_scalar_options and (bool(options) or bool(field.get("conditional_options")))
    if has_direct_options and not field.get("combobox"):
        values = value if field.get("list") and isinstance(value, list) else [value]
        accepted_values = list(options)
        if field.get("type") == "tab":
            # TabInput accepts an empty selection in addition to its options.
            accepted_values.append("")
            # Saved flows may still carry the pre-migration type names; accept
            # them the same way edge type checks do.
            for alias, canonical in TYPE_MIGRATIONS.items():
                if canonical in options:
                    accepted_values.append(alias)
        invalid_values = [item for item in values if item not in accepted_values]
        if invalid_values:
            msg = f"Invalid value for parameter '{field_name}': {invalid_values[0]!r}. Expected one of: {options!r}"
            raise ValueError(msg)

    range_spec = field.get("range_spec")
    if not isinstance(range_spec, dict):
        return

    if not isinstance(value, Real) or isinstance(value, bool):
        msg = f"Invalid value for parameter '{field_name}': {value!r}. Expected a number"
        raise ValueError(msg)  # noqa: TRY004

    # Integers are always finite; converting a very large int to float can overflow.
    if not isinstance(value, int) and not math.isfinite(value):
        msg = f"Invalid value for parameter '{field_name}': {value!r}. Expected a finite number"
        raise ValueError(msg)

    if allow_zero and value == 0:
        # Older saved Agent/LanguageModel templates have min=1, although their
        # runtime has always used zero to mean no explicit token limit.
        return

    minimum = range_spec.get("min")
    maximum = range_spec.get("max")
    if (minimum is not None and value < minimum) or (maximum is not None and value > maximum):
        bounds = f"{minimum}..{maximum}" if minimum is not None and maximum is not None else "the configured range"
        msg = f"Invalid value for parameter '{field_name}': {value!r}. Expected a value in {bounds}"
        raise ValueError(msg)


# The hidden column that ties a Smart Router route (or Score level) to its output and its edges, and
# the columns a row is recognised by.
_ROW_ID_KEY = "route_id"
_ROW_MATCH_KEYS = ("route_category", "route_description")


def _row_text(row: Any, key: str) -> str:
    # The router compares route names with lower(), so "Straße" and "Strasse" stay two routes.
    return str(row.get(key) or "").strip().lower() if isinstance(row, dict) else ""


def _keep_row_ids(current: Any, incoming: Any) -> Any:
    """Table rows sent without IDs keep the IDs of the saved rows they stand for.

    A caller that sends plain rows would otherwise get new outputs and orphan every edge. A row keeps
    the ID of the saved row with the same name or, for a renamed route, the same description, when
    exactly one saved row and one sent row share it. Every other row gets a new output: guessing, by
    position or between rows that share a description, would hand one route another's edge, which
    routes messages to the wrong place without any error. Callers keep those edges by sending IDs.
    """
    if not (isinstance(current, list) and isinstance(incoming, list)):
        return incoming
    if any(isinstance(row, dict) and row.get(_ROW_ID_KEY) for row in incoming):
        return incoming
    saved = [row for row in current if isinstance(row, dict) and row.get(_ROW_ID_KEY)]
    ids: list[str | None] = [None] * len(incoming)
    used: set[str] = set()
    for key in _ROW_MATCH_KEYS:
        saved_ids: dict[str, list[str]] = {}
        for row in saved:
            if (text := _row_text(row, key)) and row[_ROW_ID_KEY] not in used:
                saved_ids.setdefault(text, []).append(row[_ROW_ID_KEY])
        positions: dict[str, list[int]] = {}
        for i, row in enumerate(incoming):
            if ids[i] is None and (text := _row_text(row, key)):
                positions.setdefault(text, []).append(i)
        for text, sent in positions.items():
            if len(sent) == 1 and len(matches := saved_ids.get(text, [])) == 1:
                ids[sent[0]] = matches[0]
                used.add(matches[0])
    return [{**row, _ROW_ID_KEY: row_id} if row_id else row for row, row_id in zip(incoming, ids, strict=True)]


def validate_router_mode_update(template: dict, params: dict[str, Any]) -> None:
    """Reject changes that need a component refresh, including changes proposed for later approval."""
    mode = params.get("routing_mode", (template.get("routing_mode") or {}).get("value"))
    for field in ("routing_mode", "decision_kind") if mode == "Decision Model" else ("routing_mode",):
        if field in params and params[field] != (template.get(field) or {}).get("value"):
            msg = (
                f"Changing Smart Router {field} requires refreshing its fields and outputs. "
                "Change it in the editor first."
            )
            raise ValueError(msg)


def _selected_model_provider(selection: Any) -> str | None:
    """Return the canonical provider a model value names, or None if it names none."""
    # Imported here: the provider catalog is heavy and only needed for a model change.
    from lfx.base.models.unified_models import normalize_model_names_to_dicts
    from lfx.base.models.unified_models.provider_queries import _canonical_provider_name

    selection = _coerce_model_value(selection)
    first = selection[0] if isinstance(selection, list) and selection else selection
    if isinstance(first, str) and first:
        first = normalize_model_names_to_dicts(first)[0]
    provider = first.get("provider") if isinstance(first, dict) else None
    return _canonical_provider_name(provider) if isinstance(provider, str) and provider else None


def leaves_provider_without_key(template: dict, params: dict[str, Any]) -> bool:
    """Return whether ``params`` move a model to another provider and bring no ``api_key``.

    Every provider's key uses that one field, but a key belongs to the provider
    it was entered for (LE-3740), so the caller empties it. Ask before the new
    values are written: the current model is read from ``template``. A key entered
    before the first model stays, and a decision model has no key field of its own.
    """
    if "api_key" in params or not isinstance(template.get("api_key"), dict):
        return False
    for name, selected in params.items():
        field = template.get(name)
        if not isinstance(field, dict) or field.get("type") != "model" or field.get("model_type") == "decision":
            continue
        if not field.get("value"):
            continue
        previous_provider = _selected_model_provider(field["value"])
        if previous_provider is None or previous_provider != _selected_model_provider(selected):
            return True
    return False


def _previous_prompt_inputs(inner: dict) -> set[str]:
    # Older MCP flows also list escaped placeholders that matched built-in fields.
    return set((inner.get("custom_fields") or {}).get("template", [])) - {
        "_type",
        "template",
        "code",
        "tool_placeholder",
        "use_double_brackets",
    }


def prepare_prompt_inputs(flow: dict, node: dict, params: dict) -> dict | None:
    """Prepare prompt handles without mutating the node before validation succeeds."""
    if node["data"].get("type") not in {"Prompt Template", "Prompt"} or not (
        "template" in params or "use_double_brackets" in params
    ):
        return None

    from lfx.base.prompts.api_utils import process_prompt_template

    inner = node["data"]["node"]
    template = inner["template"]
    text = params.get("template", template.get("template", {}).get("value"))
    if not isinstance(text, str):
        return None
    double = params.get("use_double_brackets", template.get("use_double_brackets", {}).get("value"))
    if "use_double_brackets" in params and not isinstance(double, bool):
        msg = "use_double_brackets must be a boolean."
        raise ValueError(msg)
    inputs = {}
    process_prompt_template(
        template=text, name="template", custom_fields={}, frontend_node_template=inputs, is_mustache=double is True
    )
    previous = _previous_prompt_inputs(inner)
    for name in inputs.keys() - previous:
        if name in template:
            msg = f"Prompt variable '{name}' conflicts with an existing field."
            raise ValueError(msg)
    removed = previous - inputs.keys()
    for edge in flow["data"].get("edges", []):
        handle = (edge.get("data") or {}).get("targetHandle") or {}
        if edge.get("target") == node["data"]["id"] and handle.get("fieldName") in removed:
            msg = f"Disconnect '{handle['fieldName']}' before removing it from the prompt."
            raise ValueError(msg)
    return inputs


def configure_component(
    flow: dict,
    component_id: str,
    params: dict[str, Any],
    *,
    keep_api_key: bool = False,
) -> None:
    """Set parameters on a component (pure version — no server calls).

    Every parameter is validated first (known field, closed ``options``,
    ``range_spec`` bounds, numeric type) and only then applied, so a
    rejected call raises ``ValueError`` and leaves the flow, including
    ``load_from_db`` flags, exactly as it was.

    Model-typed fields (``template[field].type == "model"``) accept the
    canonical ``[{"provider": X, "name": Y}]`` shape. Some flow-builder
    callers (the agent's ``BuildFlowFromSpec`` and ``ConfigureComponent``
    tools) sometimes emit the spec as a JSON or YAML *string* instead.
    Without normalization, that raw string lands in
    ``template['model'].value``, the catalog falls back to
    ``provider="Unknown"``, and ``get_llm`` raises ``ValueError: missing
    a provider``. Normalize at this single choke point so every caller
    path is covered. ``params`` is mutated in place so post-configure
    helpers (e.g. ``_mirror_model_value_into_options``) read the
    canonical value.

    A model that moves to another provider takes the previous provider's
    ``api_key`` out of the component, unless ``params`` set one or the caller
    already did (``keep_api_key``).
    """
    node = _find_node(flow, component_id)
    if node is None:
        msg = f"Component not found: {component_id}"
        raise ValueError(msg)

    template = node["data"].get("node", {}).get("template", {})
    prompt_inputs = prepare_prompt_inputs(flow, node, params)
    if prompt_inputs is not None:
        previous = _previous_prompt_inputs(node["data"]["node"])
        template = {**prompt_inputs, **template}
        for name in previous:
            if name not in prompt_inputs:
                template.pop(name, None)

    normalized_params: dict[str, Any] = {}
    for key, raw_value in params.items():
        if key not in template:
            available = [k for k in template if isinstance(template[k], dict)]
            msg = f"Unknown parameter '{key}' on component '{component_id}'. Available: {available}"
            raise ValueError(msg)
        if not isinstance(template[key], dict):
            # Reserved non-field entries (e.g. "_type", metadata strings) are not
            # configurable; wrapping them would corrupt the node. Reject instead.
            available = [k for k in template if isinstance(template[k], dict)]
            msg = (
                f"Parameter '{key}' on component '{component_id}' is not a configurable "
                f"field (reserved template entry). Available: {available}"
            )
            # Why: this function's contract raises ValueError for every config
            # error (see sibling check + test_configure_unknown_field_raises);
            # callers catch ValueError. TypeError would break that contract.
            raise ValueError(msg)  # noqa: TRY004
        value = raw_value
        if template[key].get("type") == "model":
            value = _coerce_model_value(value)
        if node["data"].get("type") == "SmartRouter" and key in {"routes", "score_levels"}:
            value = _keep_row_ids(template[key].get("value"), value)
        normalized_params[key] = value

    candidate_values = {key: field.get("value") for key, field in template.items() if isinstance(field, dict)}
    candidate_values.update(normalized_params)
    resolved_options = {
        key: resolve_conditional_options(field, candidate_values)
        for key, field in template.items()
        if isinstance(field, dict) and field.get("conditional_options")
    }
    # Use the whole proposed configuration regardless of parameter order, but
    # preserve the existing contract of validating only explicitly supplied values.
    for key in normalized_params:
        field = template[key]
        if key in resolved_options:
            field = {**field, "options": resolved_options[key]}
        _validate_configured_value(
            key,
            field,
            candidate_values[key],
            allow_zero=key == "max_tokens" and node["data"].get("type") in {"Agent", "LanguageModelComponent"},
        )

    router_outputs = None
    if node["data"].get("type") == "SmartRouter":
        validate_router_mode_update(template, normalized_params)
        decision = candidate_values.get("routing_mode") == "Decision Model"
        kind = candidate_values.get("decision_kind", "Choice")
        table = "score_levels" if decision and kind == "Score" else "routes"
        if table in normalized_params and not (decision and kind == "Boolean"):
            rows = normalized_params[table]
            prefix = "level_" if table == "score_levels" else "category_"
            outputs = node["data"]["node"].get("outputs", [])
            saved_ids = {output["name"] for output in outputs if output.get("name", "").startswith(prefix)}
            ids = (
                [row.get("route_id") if isinstance(row, dict) else None for row in rows]
                if isinstance(rows, list)
                else []
            )
            if (
                not saved_ids
                or any(not isinstance(route_id, str) for route_id in ids)
                or len(ids) != len(saved_ids)
                or set(ids) != saved_ids
            ):
                msg = (
                    f"Changing Smart Router {table} would require updating its outputs. "
                    "Add or remove routes in the editor first; to rename a route, keep its route_id."
                )
                raise ValueError(msg)
            outputs_by_id = {output["name"]: output for output in outputs}
            router_outputs = [
                {**outputs_by_id[row["route_id"]], "display_name": row.get("route_category") or ""} for row in rows
            ] + [output for output in outputs if output["name"] not in saved_ids]

    # Validate every parameter before changing either the flow or caller's params.
    if prompt_inputs is not None:
        inner = node["data"]["node"]
        inner["template"] = template
        inner["custom_fields"] = {**(inner.get("custom_fields") or {}), "template": list(prompt_inputs)}
    params.update(normalized_params)
    for key, options in resolved_options.items():
        template[key]["options"] = options
    if not keep_api_key and leaves_provider_without_key(template, normalized_params):
        normalized_params["api_key"] = ""
    for key, value in normalized_params.items():
        template[key]["value"] = value
        # Values supplied through the configure API are explicit literals, just
        # like values set through Component.set_input_value(). Do not reinterpret
        # them as global-variable names merely because the field defaults to
        # load_from_db=True (notably SecretStrInput credentials).
        if "load_from_db" in template[key]:
            template[key]["load_from_db"] = False
    if router_outputs is not None:
        node["data"]["node"]["outputs"] = router_outputs


def get_component(flow: dict, component_id: str) -> dict:
    """Get information about a component in a flow."""
    node = _find_node(flow, component_id)
    if node is None:
        msg = f"Component not found: {component_id}"
        raise ValueError(msg)

    node_data = node.get("data", {})
    node_config = node_data.get("node", {})
    template = node_config.get("template", {})

    params = {}
    for key, field in template.items():
        if isinstance(field, dict):
            params[key] = field.get("value")

    return {
        "id": _node_id(node),
        "display_name": node_config.get("display_name", node_data.get("type", "")),
        "type": node_data.get("type", ""),
        "params": params,
        "outputs": node_config.get("outputs", []),
    }


def list_components(flow: dict) -> list[dict]:
    """List all components in a flow."""
    results = []
    for node in flow.get("data", {}).get("nodes", []):
        node_data = node.get("data", {})
        node_config = node_data.get("node", {})
        results.append(
            {
                "id": _node_id(node),
                "display_name": node_config.get("display_name", node_data.get("type", "")),
                "type": node_data.get("type", ""),
            }
        )
    return results


def needs_server_update(template: dict, field: str) -> bool:
    """Check if setting a field requires server-side template regeneration.

    The frontend triggers /custom_component/update on value change only when
    the field has real_time_refresh=True. tool_mode is handled separately.
    """
    if field == "tool_mode":
        return True
    field_def = template.get(field, {})
    if not isinstance(field_def, dict):
        return False
    return bool(field_def.get("real_time_refresh"))


def _find_node(flow: dict, component_id: str) -> dict | None:
    """Find a node by component ID."""
    for node in flow.get("data", {}).get("nodes", []):
        if _node_id(node) == component_id:
            return node
    return None
