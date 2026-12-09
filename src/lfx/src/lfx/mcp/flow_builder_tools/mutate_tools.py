"""Graph-mutation tools (add/remove/connect/configure components).

Every mutation pushes a ``flow_update`` event via ``_emit`` so the
assistant service can stream it back to the canvas. Tools here are the
ones whose effects the user sees on the canvas immediately.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

from lfx.base.models.provider_registry import get_registry_snapshot, model_component_provider_id, resolve_provider_id
from lfx.custom import Component
from lfx.graph.flow_builder.component import (
    CUSTOM_COMPONENT_CANVAS_TYPE,
    FLOW_BUILDER_REGISTRY_TYPE_KEY,
    FLOW_BUILDER_UNTRUSTED_CUSTOM_KEY,
    reject_harness_binding_inputs,
    validate_router_mode_update,
)
from lfx.graph.flow_builder.component import (
    _coerce_model_value as fb_coerce_model_value,
)
from lfx.graph.flow_builder.component import (
    add_component as fb_add_component,
)
from lfx.graph.flow_builder.component import (
    configure_component as fb_configure,
)
from lfx.graph.flow_builder.component import (
    remove_component as fb_remove_component,
)
from lfx.graph.flow_builder.connect import add_connection as fb_add_connection
from lfx.graph.flow_builder.layout import layout_flow
from lfx.io import MessageTextInput, Output
from lfx.log.logger import logger
from lfx.schema import Data
from lfx.services.model_provider_policy import (
    ModelProviderPolicyError,
    ModelProviderPolicyPurpose,
    resolve_model_provider_policy,
)

from ._state import (
    _emit,
    _ensure_working_flow,
    _find_node,
    _load_registry_user_aware,
    emit_tool_start,
    node_existed_at_start,
    should_apply_edits_live,
    should_propose_existing_edits,
)
from .edit_tools import emit_field_edit_proposal


class AddComponent(Component):
    display_name = "Add Component"
    description = "Add a component to the user's flow canvas. Returns the component's id."
    icon = "Plus"
    name = "AddComponent"

    inputs = [
        MessageTextInput(
            name="component_type",
            display_name="Component Type",
            info="Component type name (e.g. 'ChatInput', 'OpenAIModel'). Use search_components to find types.",
            required=True,
            tool_mode=True,
        ),
    ]

    outputs = [
        Output(name="result", display_name="Result", method="add_component"),
    ]

    def add_component(self) -> Data:
        emit_tool_start("add_component", component_type=self.component_type)
        registry = _load_registry_user_aware()
        flow = _ensure_working_flow()
        try:
            provider_id = _registry_component_provider_id(registry, self.component_type)
            _require_allowed_model_providers({provider_id} if provider_id else set(), user_id=_current_policy_user_id())
            result = fb_add_component(flow, self.component_type, registry)
            layout_flow(flow)
            _emit("add_component", node=flow["data"]["nodes"][-1])
            text = f"Added {self.component_type} ({result['id']})"
            return Data(data={"id": result["id"], "type": self.component_type, "text": text})
        except ModelProviderPolicyError as e:
            logger.warning("add_component blocked by model-provider policy: %s", e)
            return Data(data={"error": str(e)})
        except (ValueError, KeyError) as e:
            logger.warning("add_component failed: %s", e)
            return Data(data={"error": str(e)})


class RemoveComponent(Component):
    display_name = "Remove Component"
    description = "Remove a component and its connections from the flow."
    icon = "Trash2"
    name = "RemoveComponent"

    inputs = [
        MessageTextInput(
            name="component_id",
            display_name="Component ID",
            info="The component ID to remove (e.g. 'ChatInput-a1B2c').",
            required=True,
            tool_mode=True,
        ),
    ]

    outputs = [
        Output(name="result", display_name="Result", method="remove_component"),
    ]

    def remove_component(self) -> Data:
        emit_tool_start("remove_component", component_id=self.component_id)
        flow = _ensure_working_flow()
        try:
            fb_remove_component(flow, self.component_id)
            layout_flow(flow)
            _emit("remove_component", component_id=self.component_id)
            return Data(data={"removed": self.component_id, "text": f"Removed {self.component_id}"})
        except (ValueError, KeyError) as e:
            logger.warning("remove_component failed: %s", e)
            return Data(data={"error": str(e)})


def _sync_model_input_connection_mode(flow: dict, target_id: str, target_input: str) -> None:
    """Flip ``_connectionMode`` on a model-input target so the canvas renders the edge.

    Why: ModelInput targets (``type='model'``) render an inline dropdown by default.
    The "Connect other models" UX switches the field to connection mode by setting
    ``_connectionMode=true`` on the node — only THEN does the left handle accept
    an external model edge visibly. Mirror that flag at connect time, otherwise
    the edge exists in state but the dropdown still hides it.
    """
    target_node = _find_node(flow, target_id)
    if target_node is None:
        return
    target_template = target_node.get("data", {}).get("node", {}).get("template", {})
    target_field = target_template.get(target_input) or {}
    if not (isinstance(target_field, dict) and target_field.get("type") == "model"):
        return
    target_node["data"]["_connectionMode"] = True
    _emit("set_connection_mode", component_id=target_id, enabled=True)


def _emit_source_tool_mode_if_flipped(flow: dict, source_id: str, source_output: str) -> None:
    """Tell the canvas the source node was flipped to tool mode on connect.

    When connecting ``X.component_as_tool -> Agent.tools``, ``add_connection``
    flips X into tool mode IN THE WORKING FLOW: its outputs collapse to the
    single synthesized ``component_as_tool`` (Toolset) output. The ``connect``
    event only carries the EDGE — it never surfaces X's new outputs. Without
    this, the canvas keeps rendering X's OLD output, the edge's
    ``component_as_tool`` source handle has no matching handle on the node, and
    the edge silently fails to render — the "says it connected but didn't" bug.
    Emit the flipped node's outputs so the frontend re-renders X in tool mode
    and the edge can attach.
    """
    if source_output != "component_as_tool":
        return
    node = _find_node(flow, source_id)
    if node is None:
        return
    inner = node.get("data", {}).get("node", {})
    if not inner.get("tool_mode"):
        return
    _emit("enable_tool_mode", component_id=source_id, outputs=inner.get("outputs", []))


def _reconcile_source_selected_output(flow: dict, source_id: str, source_output: str) -> None:
    """Mirror the connected output as the source node's ``selected_output``.

    Why: the frontend reads ``data.selected_output`` (top-level on the ReactFlow
    node) to decide which output handle is rendered for components with multiple
    outputs. Without this the edge exists but the node label stays on the
    default output, looking unconnected. For a single/zero-output source, also
    reconcile a stale ``selected_output`` left by a prior wiring.
    """
    source_node = _find_node(flow, source_id)
    if source_node is None:
        return
    outputs = source_node.get("data", {}).get("node", {}).get("outputs", [])
    if len(outputs) > 1:
        source_node["data"]["selected_output"] = source_output
        _emit("select_output", component_id=source_id, output_name=source_output)
        return
    # Single/zero output (e.g. tool-mode collapsed them): a leftover
    # selected_output from a prior wiring would point at a removed output.
    output_names = {o.get("name") for o in outputs if isinstance(o, dict)}
    stale = source_node["data"].get("selected_output")
    if stale is None or stale in output_names:
        return
    source_node["data"].pop("selected_output", None)
    if outputs:
        _emit("select_output", component_id=source_id, output_name=outputs[0].get("name", ""))


def _current_policy_user_id() -> str | None:
    """Return the request user when lfx is hosted by Langflow."""
    try:
        from langflow.agentic.services.user_components_context import current_user_id
    except ImportError:
        return None
    return current_user_id()


def _model_providers_in_template(template: dict, params: dict | None = None) -> set[str]:
    """Extract providers from model selections and their scalar provider override."""
    providers: set[str] = set()
    has_model_field = False
    for field_name, field in template.items():
        if not isinstance(field, dict) or field.get("type") != "model":
            continue
        has_model_field = True
        value = params.get(field_name, field.get("value")) if params is not None else field.get("value")
        normalized = fb_coerce_model_value(value)
        if not isinstance(normalized, list):
            continue
        for entry in normalized:
            if not isinstance(entry, dict):
                continue
            provider = entry.get("provider")
            if isinstance(provider, str) and provider.strip():
                providers.add(provider.strip())

    # Unified LanguageModel/EmbeddingModel wrappers can replace the provider
    # selected in their ModelInput at runtime through a scalar `provider`
    # field. Treat that override as part of the model configuration too.
    provider_field = template.get("provider")
    if has_model_field and isinstance(provider_field, dict):
        provider = (
            params.get("provider", provider_field.get("value")) if params is not None else provider_field.get("value")
        )
        if isinstance(provider, str) and provider.strip():
            providers.add(provider.strip())
    return providers


def _model_providers_in_params(flow: dict, component_id: str, params: dict) -> set[str]:
    """Extract provider names from model configuration without mutating the flow."""
    node = _find_node(flow, component_id)
    if node is None:
        return set()
    node_data = node.get("data", {})
    component = node_data.get("node", {})
    template = component.get("template", {}) if isinstance(component, dict) else {}
    providers = _model_providers_in_template(template, params) if isinstance(template, dict) else set()
    if provider_id := _stored_component_provider_id(node_data, _load_registry_user_aware()):
        providers.add(provider_id)
    return providers


def _stored_component_provider_id(node_data: dict, registry: dict[str, dict] | None = None) -> str | None:
    """Return a stored node's standalone provider identity without losing custom provenance."""
    component = node_data.get("node")
    component_type = node_data.get("type")
    if not isinstance(component, dict) or not isinstance(component_type, str):
        return None

    is_untrusted_custom = (
        component_type == CUSTOM_COMPONENT_CANVAS_TYPE or node_data.get(FLOW_BUILDER_UNTRUSTED_CUSTOM_KEY) is True
    )
    if is_untrusted_custom:
        registry_type = node_data.get(FLOW_BUILDER_REGISTRY_TYPE_KEY)
        if not isinstance(registry_type, str) or not registry_type:
            # Older stored CustomComponent nodes lack flow-builder provenance.
            # Keep them in a denied-by-default custom namespace rather than
            # trusting provider metadata serialized with the flow.
            registry_type = CUSTOM_COMPONENT_CANVAS_TYPE
        return _registry_component_provider_id(
            {registry_type: {**component, "custom": True}},
            registry_type,
        )

    if registry is not None and isinstance(registry.get(component_type), dict):
        # Stored node metadata is editable flow data. When the type still
        # exists, classify it from the current trusted registry entry.
        return _registry_component_provider_id(registry, component_type)

    # Registry-miss compatibility for older saved nodes: keep the stored
    # component shape needed to derive its legacy identity, but never accept a
    # serialized exemption or structural ModelInput delegation. The explicit
    # standalone mode makes this path fail closed under a restrictive policy.
    legacy_component = {**component, "model_provider_policy_mode": "standalone"}
    legacy_component.pop("custom", None)
    metadata = legacy_component.get("metadata")
    if isinstance(metadata, dict):
        legacy_component["metadata"] = {
            key: value for key, value in metadata.items() if key != "model_provider_policy_mode"
        }
    return _registry_component_provider_id({component_type: legacy_component}, component_type)


def _registry_component_provider_id(registry: dict[str, dict], component_type: str) -> str | None:
    """Return the provider ID for a standalone model component registry entry."""
    entry = registry.get(component_type)
    if not isinstance(entry, dict):
        return None
    template = entry.get("template")
    metadata = entry.get("metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    is_user_overlay = entry.get("custom") is True
    if "model_provider_policy_mode" in entry:
        policy_mode = entry["model_provider_policy_mode"]
        has_explicit_policy_mode = True
    elif "model_provider_policy_mode" in metadata:
        policy_mode = metadata["model_provider_policy_mode"]
        has_explicit_policy_mode = True
    else:
        policy_mode = None
        has_explicit_policy_mode = False

    # Only static, platform-built entries may delegate or opt out. User
    # overlays carry source and metadata authored by the user, so neither may
    # create an authorization exemption.
    if not is_user_overlay and policy_mode in {"delegate", "none"}:
        return None

    has_model_field = isinstance(template, dict) and any(
        isinstance(field, dict) and field.get("type") == "model" for field in template.values()
    )
    if not is_user_overlay and not has_explicit_policy_mode and has_model_field:
        # Compatibility for legacy platform-built unified selectors that
        # predate explicit policy-mode metadata. An explicit unknown mode
        # fails closed to standalone instead of taking this structural path.
        return None
    base_classes = entry.get("base_classes")
    if not isinstance(base_classes, list) or not {"LanguageModel", "Embeddings"}.intersection(base_classes):
        return None
    if is_user_overlay:
        # Overlay metadata and class attributes are user-authored, including
        # model_provider_id/display_name. Bind policy to the trusted registry
        # key under a separate namespace instead of accepting a claimed core
        # provider identity.
        return f"custom-{resolve_provider_id(component_type)}"
    component = SimpleNamespace(
        display_name=entry.get("display_name"),
        model_provider_id=entry.get("model_provider_id") or metadata.get("model_provider_id"),
    )
    return model_component_provider_id(component, module_name=entry.get("module") or metadata.get("module"))


def _model_providers_in_flow_spec(spec: str, registry: dict[str, dict]) -> set[str]:
    """Extract every provider a full-flow spec would configure, without building it."""
    from lfx.graph.flow_builder.spec import parse_flow_spec

    parsed = parse_flow_spec(spec)
    node_types = {node["id"]: node["type"] for node in parsed["nodes"]}
    providers = {
        provider_id
        for component_type in node_types.values()
        if (provider_id := _registry_component_provider_id(registry, component_type))
    }
    for node_id, params in parsed.get("config", {}).items():
        entry = registry.get(node_types.get(node_id, ""))
        template = entry.get("template") if isinstance(entry, dict) else None
        if not isinstance(template, dict):
            continue
        providers.update(_model_providers_in_template(template, params))
    return providers


def _model_providers_in_flow(flow: dict, registry: dict[str, dict]) -> set[str]:
    """Extract configured providers from a built flow before it is persisted."""
    providers: set[str] = set()
    for node in flow.get("data", {}).get("nodes", []):
        node_data = node.get("data", {})
        if provider_id := _stored_component_provider_id(node_data, registry):
            providers.add(provider_id)
        template = node_data.get("node", {}).get("template", {})
        if not isinstance(template, dict):
            continue
        providers.update(_model_providers_in_template(template))
    return providers


def _filter_registry_by_model_provider_policy(registry: dict[str, dict]) -> dict[str, dict]:
    """Hide standalone provider components denied for configuration."""
    providers_by_type = {
        component_type: provider_id
        for component_type in registry
        if (provider_id := _registry_component_provider_id(registry, component_type))
    }
    if not providers_by_type:
        return registry
    policy = resolve_model_provider_policy(
        user_id=_current_policy_user_id(),
        providers=[*get_registry_snapshot().provider_ids, *providers_by_type.values()],
        purpose=ModelProviderPolicyPurpose.CONFIGURE,
    )
    return {
        component_type: entry
        for component_type, entry in registry.items()
        if (provider_id := providers_by_type.get(component_type)) is None or policy.allows(provider_id)
    }


def require_allowed_model_values(template: dict, values: dict, *, user_id: str | None) -> None:
    """Refuse ``values`` for ``template``'s model fields unless ``user_id``'s CONFIGURE policy allows their providers.

    Each model value other than None must read as a list of models that each name a provider, so no value skips the
    check. Raises ``ValueError`` for a value that does not, and ``ModelProviderPolicyError`` for a provider the policy
    hides.
    """
    for name, field in template.items():
        if values.get(name) is None or not isinstance(field, dict) or field.get("type") != "model":
            continue
        entries = fb_coerce_model_value(values[name])
        readable = (
            isinstance(entries, list)
            and entries
            and all(
                isinstance(entry, dict) and isinstance(entry.get("provider"), str) and entry["provider"].strip()
                for entry in entries
            )
        )
        if not readable:
            msg = (
                f"{name} takes a list of models that each name a provider, "
                'such as [{"name": "gpt-4o", "provider": "OpenAI"}].'
            )
            raise ValueError(msg)
    _require_allowed_model_providers(_model_providers_in_template(template, values), user_id=user_id)


def _require_allowed_model_providers(providers: set[str], *, user_id: str | None) -> None:
    """Require CONFIGURE policy before model values reach configuration or catalogs."""
    if not providers:
        return
    policy = resolve_model_provider_policy(
        user_id=user_id,
        providers=[*get_registry_snapshot().provider_ids, *providers],
        purpose=ModelProviderPolicyPurpose.CONFIGURE,
    )
    for provider in providers:
        policy.require(provider)


def _check_configure_params(flow: dict, component_id: str, params: dict) -> None:
    """Refuse params that configure_component's alternate paths must not apply or propose."""
    _require_allowed_model_providers(
        _model_providers_in_params(flow, component_id, params), user_id=_current_policy_user_id()
    )
    reject_harness_binding_inputs(component_id, params)
    node = _find_node(flow, component_id)
    if node and node["data"].get("type") == "SmartRouter":
        validate_router_mode_update(node["data"]["node"].get("template", {}), params)


class ConnectComponents(Component):
    display_name = "Connect Components"
    description = "Connect an output of one component to an input of another."
    icon = "Link"
    name = "ConnectComponents"

    inputs = [
        MessageTextInput(name="source_id", display_name="Source ID", required=True, tool_mode=True),
        MessageTextInput(name="source_output", display_name="Source Output", required=True, tool_mode=True),
        MessageTextInput(name="target_id", display_name="Target ID", required=True, tool_mode=True),
        MessageTextInput(name="target_input", display_name="Target Input", required=True, tool_mode=True),
    ]

    outputs = [
        Output(name="result", display_name="Result", method="connect_components"),
    ]

    def connect_components(self) -> Data:
        # B3: model-input mirroring + selected-output reconciliation live in
        # module-private helpers above so this orchestrator stays flat (CC ≤ 3).
        emit_tool_start("connect_components", source_id=self.source_id, target_id=self.target_id)
        flow = _ensure_working_flow()
        # Only the tool-mode capability check reads the registry, and loading it
        # walks the user's component overlay — keep ordinary edges off that path.
        registry = _load_registry_user_aware() if self.source_output == "component_as_tool" else None
        try:
            fb_add_connection(
                flow,
                self.source_id,
                self.source_output,
                self.target_id,
                self.target_input,
                registry=registry,
            )
            layout_flow(flow)
            _sync_model_input_connection_mode(flow, self.target_id, self.target_input)
            # Flip tool-mode BEFORE emitting the edge, else the source node has
            # no `component_as_tool` handle yet and the edge never attaches.
            _emit_source_tool_mode_if_flipped(flow, self.source_id, self.source_output)
            edge = flow["data"]["edges"][-1]
            _emit("connect", edge=edge)
            _reconcile_source_selected_output(flow, self.source_id, self.source_output)
            return Data(
                data={
                    "text": f"Connected {self.source_id}.{self.source_output} -> {self.target_id}.{self.target_input}",
                }
            )
        except (ValueError, KeyError) as e:
            logger.warning("connect_components failed: %s", e)
            return Data(data={"error": str(e)})


class ConfigureComponent(Component):
    display_name = "Configure Component"
    description = "Set one or more parameters on a component. Pass a JSON dict for multiple params at once."
    icon = "Settings"
    name = "ConfigureComponent"

    inputs = [
        MessageTextInput(name="component_id", display_name="Component ID", required=True, tool_mode=True),
        MessageTextInput(
            name="params",
            display_name="Parameters",
            info='JSON dict of params to set, e.g. \'{"model_name": "gpt-4o", "temperature": 0.7}\'',
            required=True,
            tool_mode=True,
        ),
    ]

    outputs = [
        Output(name="result", display_name="Result", method="configure_component"),
    ]

    def configure_component(self) -> Data:
        emit_tool_start("configure_component", component_id=self.component_id)
        flow = _ensure_working_flow()

        # Accept params as dict (from tool framework) or JSON string
        raw = self.params
        if isinstance(raw, dict):
            params = raw
        else:
            raw = (raw or "").strip()
            try:
                params = json.loads(raw)
                if not isinstance(params, dict):
                    return Data(data={"error": f"params must be a JSON object, got {type(params).__name__}"})
            except json.JSONDecodeError:
                return Data(data={"error": f'Invalid JSON in params: {raw!r}. Use format: {{"key": "value"}}'})

        try:
            _check_configure_params(flow, self.component_id, params)
        except (ModelProviderPolicyError, ValueError) as e:
            logger.warning("configure_component rejected: %s", e)
            return Data(data={"error": str(e)})

        # Deterministic review gate (Bug B): editing a TEXT field on a pre-existing
        # component is surfaced as a reviewable diff; model/number/bool still apply live.
        if (
            should_propose_existing_edits()
            and node_existed_at_start(self.component_id)
            and not should_apply_edits_live()
        ):
            text_params = {k: v for k, v in params.items() if isinstance(v, str) and k != "model"}
            if text_params:
                proposed: list[str] = [
                    k for k, v in text_params.items() if emit_field_edit_proposal(flow, self.component_id, k, v)
                ]
                remaining = {k: v for k, v in params.items() if k not in proposed}
                if remaining:
                    try:
                        fb_configure(flow, self.component_id, remaining)
                        _fill_missing_model_names(flow, self.component_id, remaining)
                        _mirror_model_value_into_options(flow, self.component_id, remaining)
                        node = _find_node(flow, self.component_id)
                        _emit(
                            "configure",
                            component_id=self.component_id,
                            params=remaining,
                            **(
                                {"outputs": node["data"]["node"]["outputs"]}
                                if node["data"].get("type") == "SmartRouter" and "outputs" in node["data"]["node"]
                                else {}
                            ),
                        )
                    except (ValueError, KeyError) as e:
                        logger.warning("configure_component (non-text remainder) failed: %s", e)
                        return Data(data={"error": str(e)})
                if proposed:
                    fields = ", ".join(proposed)
                    return Data(
                        data={
                            "text": f"Proposed changes to {fields} on {self.component_id} (pending user approval)",
                            "proposed": proposed,
                        }
                    )

        try:
            # fb_configure normalizes the model spec (JSON/YAML/dict/list) in place;
            # the fill + mirror steps below then read the canonical list[dict].
            fb_configure(flow, self.component_id, params)
            # Provider-only selections get the catalog default name, then mirror
            # into `options` so the dropdown matches instead of its own fallback.
            _fill_missing_model_names(flow, self.component_id, params)
            _mirror_model_value_into_options(flow, self.component_id, params)
            node = _find_node(flow, self.component_id)
            _emit(
                "configure",
                component_id=self.component_id,
                params=params,
                **(
                    {"outputs": node["data"]["node"]["outputs"]}
                    if node["data"].get("type") == "SmartRouter" and "outputs" in node["data"]["node"]
                    else {}
                ),
            )
            summary = ", ".join(f"{k}={v!r}" for k, v in params.items())
            return Data(data={"text": f"Set {summary} on {self.component_id}", "configured": list(params.keys())})
        except (ValueError, KeyError) as e:
            logger.warning("configure_component failed: %s", e)
            return Data(data={"error": str(e)})


def _mirror_model_value_into_options(flow: dict, component_id: str, params: dict) -> None:
    """Mirror the new ModelInput selection into the field's `options` array.

    For each ModelInput field touched in `params`, ensure the new selection
    is present in the field's `options` array. No-op for non-model fields.
    Idempotent: existing entries with the same name+provider are not
    duplicated.
    """
    node = _find_node(flow, component_id)
    if node is None:
        return
    template = node.get("data", {}).get("node", {}).get("template", {})
    for field_name, value in params.items():
        field = template.get(field_name)
        if not isinstance(field, dict) or field.get("type") != "model":
            continue
        if not isinstance(value, list) or not value:
            continue
        first = value[0]
        if not isinstance(first, dict):
            continue
        new_name = first.get("name")
        new_provider = first.get("provider")
        if not new_name:
            continue
        options = field.get("options") or []
        if any(
            isinstance(o, dict) and o.get("name") == new_name and o.get("provider") == new_provider for o in options
        ):
            continue
        options.append({"name": new_name, "provider": new_provider})
        field["options"] = options


def _resolve_default_model_name(provider: str, model_type: str | None = None) -> str | None:
    """Return the provider's catalog default model name of the field's kind, or None if unknown."""
    _require_allowed_model_providers({provider}, user_id=_current_policy_user_id())

    from lfx.base.models.unified_models import get_unified_models_detailed

    # ModelInput kinds map onto catalog model types; a decision model never fills a chat field.
    catalog_type = {"embedding": "embeddings", "decision": "decision"}.get(model_type or "", "llm")
    detailed = get_unified_models_detailed(
        providers=[provider],
        only_defaults=True,
        include_unsupported=False,
        include_deprecated=False,
        model_type=catalog_type,
    )
    for entry in detailed:
        for model in entry.get("models", []):
            name = model.get("model_name")
            if name:
                return name
    return None


def _fill_missing_model_names(flow: dict, component_id: str, params: dict) -> None:
    """Fill a provider-only model selection with the provider's default model.

    A bare ``[{"provider": X}]`` (no name) otherwise leaves the canvas dropdown
    to silently pick the provider's newest model, diverging from what the
    assistant reported. Resolving the default keeps value, options and the
    result text on the same concrete model. ``params`` shares the value object
    set by ``fb_configure``, so mutating it updates the node template too.
    """
    node = _find_node(flow, component_id)
    if node is None:
        return
    template = node.get("data", {}).get("node", {}).get("template", {})
    for field_name, value in params.items():
        field = template.get(field_name)
        if not isinstance(field, dict) or field.get("type") != "model":
            continue
        if not isinstance(value, list) or not value or not isinstance(value[0], dict):
            continue
        entry = value[0]
        if entry.get("name") or not entry.get("provider"):
            continue
        default_name = _resolve_default_model_name(entry["provider"], field.get("model_type"))
        if default_name:
            entry["name"] = default_name
