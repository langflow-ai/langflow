from __future__ import annotations

import asyncio
import re
from collections import Counter
from copy import deepcopy
from typing import TYPE_CHECKING, Any, Literal

import pandas as pd

# LangChain resolves these annotations at runtime to inject config and callback managers.
from langchain_core.callbacks import AsyncCallbackManagerForToolRun, CallbackManagerForToolRun  # noqa: TC002
from langchain_core.runnables import RunnableConfig  # noqa: TC002
from langchain_core.tools import BaseTool, ToolException
from langchain_core.tools.structured import StructuredTool
from pydantic import PrivateAttr
from typing_extensions import override

from lfx.base.tools.constants import TOOL_OUTPUT_NAME
from lfx.log.logger import logger
from lfx.schema.data import Data
from lfx.schema.message import Message
from lfx.serialization.serialization import serialize
from lfx.services.auth.utils import run_sync_auth_validation
from lfx.services.tracing.base import callback_invocation_scope

if TYPE_CHECKING:
    from collections.abc import Callable

    from langchain_core.callbacks import Callbacks

    from lfx.custom.custom_component.component import Component
    from lfx.events.event_manager import EventManager
    from lfx.inputs.inputs import InputTypes
    from lfx.io import Output
    from lfx.schema.dotdict import dotdict

TOOL_TYPES_SET = {"Tool", "BaseTool", "StructuredTool"}


class ComponentStructuredTool(StructuredTool):
    """StructuredTool that keeps JSON-safe component results as LangChain artifacts."""

    response_format: Literal["content_and_artifact"] = "content_and_artifact"
    _component: Component | None = PrivateAttr(default=None)
    _policy_tag: str = PrivateAttr(default="")
    _policy_name: str = PrivateAttr(default="")
    _approval_actions: tuple[str, ...] = PrivateAttr(default=())
    _metadata_configured: bool = PrivateAttr(default=False)

    def __init__(self, *, source_component: Component | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._component = source_component

    def capture_policy(self) -> None:
        """Keep the build-time policy stable across runtime tool renaming."""
        metadata = self.metadata or {}
        self._policy_tag = self.tags[0] if self.tags else self.name
        self._policy_name = self.name
        self._approval_actions = tuple(metadata.get("approval_actions") or ())
        self._metadata_configured = "approval_actions" in metadata

    def bind_component(self, component: Component) -> None:
        self._component = component
        self.capture_policy()

    async def validate_runtime_authorization(self) -> None:
        from lfx.graph.graph.base import Graph
        from lfx.services.deps import get_auth_service

        component = self._component
        if component is None:
            return
        # Agent Tool Catalog tools have no node; the Agent's node and the row id locate their saved settings.
        owner, catalog_row_id = getattr(component, "_tool_catalog_owner", (component, None))
        graph = getattr(owner, "graph", None)
        if not isinstance(graph, Graph):
            return
        auth = get_auth_service()
        if auth is None:
            return
        try:
            await auth.validate_execution_user(graph.user_id, principal=getattr(graph, "execution_principal", None))
        except Exception as exc:
            msg = "Execution user is inactive or unavailable"
            raise ToolException(msg) from exc
        if not graph.flow_id or not graph.runs_stored_flow:
            return
        # Only catalog calls pass the row id, so auth services without the parameter keep serving wired tools.
        catalog_kwargs: dict[str, str] = {"catalog_row_id": catalog_row_id} if catalog_row_id else {}
        if digest := getattr(component, "_created_tool_digest", None):
            catalog_kwargs["created_tool_digest"] = digest
        try:
            await auth.validate_tool_call(
                flow_id=str(graph.source_flow_id or graph.flow_id),
                component_id=owner.get_id(),
                tool_tag=self._policy_tag,
                tool_name=self._policy_name,
                approval_actions=self._approval_actions,
                metadata_configured=self._metadata_configured,
                **catalog_kwargs,
            )
        except Exception as exc:
            msg = "Tool settings changed or are unavailable. Start a new run before calling this tool."
            raise ToolException(msg) from exc

    @override
    def _to_args_and_kwargs(self, tool_input: str | dict, tool_call_id: str | None) -> tuple[tuple, dict]:
        # The schema hides a created tool's fixed fields, and pydantic would silently drop one the model sends anyway.
        fixed = getattr(self._component, "_created_tool_fixed_fields", ())
        if isinstance(tool_input, dict) and (sent := sorted(set(fixed) & tool_input.keys())):
            msg = f"{sent[0]} is fixed for this tool and can't be set."
            raise ToolException(msg)
        return super()._to_args_and_kwargs(tool_input, tool_call_id)

    @staticmethod
    def _content_and_artifact(content: Any) -> tuple[Any, Any | None]:
        artifact = None if isinstance(content, str) else serialize(content)
        return content, artifact

    @override
    def _run(
        self,
        *args: Any,
        config: RunnableConfig,
        run_manager: CallbackManagerForToolRun | None = None,
        **kwargs: Any,
    ) -> tuple[Any, Any | None]:
        config = config or {}
        run_sync_auth_validation(self.validate_runtime_authorization)
        with callback_invocation_scope(config.get("callbacks") or []):
            content = super()._run(*args, config=config, run_manager=run_manager, **kwargs)
        return self._content_and_artifact(content)

    @override
    async def _arun(
        self,
        *args: Any,
        config: RunnableConfig,
        run_manager: AsyncCallbackManagerForToolRun | None = None,
        **kwargs: Any,
    ) -> tuple[Any, Any | None]:
        config = config or {}
        if self.coroutine is None:
            # StructuredTool falls back to self._run, which already returns the
            # content-and-artifact tuple. Wrapping it again would nest the tuple.
            with callback_invocation_scope(config.get("callbacks") or []):
                return await super()._arun(*args, config=config, run_manager=run_manager, **kwargs)
        await self.validate_runtime_authorization()
        with callback_invocation_scope(config.get("callbacks") or []):
            content = await super()._arun(*args, config=config, run_manager=run_manager, **kwargs)
        return self._content_and_artifact(content)


def _get_input_type(input_: InputTypes):
    if input_.input_types:
        if len(input_.input_types) == 1:
            return input_.input_types[0]
        return " | ".join(input_.input_types)
    return input_.field_type


def build_description(component: Component, output=None) -> str:
    """Build tool description, preferring output-level info over component description."""
    if output and getattr(output, "info", None):
        return output.info
    return component.description or ""


async def send_message_noop(
    message: Message,
    id_: str | None = None,  # noqa: ARG001
    *,
    skip_db_update: bool = False,  # noqa: ARG001
) -> Message:
    """No-op implementation of send_message."""
    return message


def patch_components_send_message(component: Component):
    old_send_message = component.send_message
    component.send_message = send_message_noop  # type: ignore[method-assign, assignment]
    return old_send_message


def _resolve_local_method(component: Component, output_method: Callable, method_name: str) -> Callable:
    """Resolve an output method against the per-invocation component copy.

    ``method_name`` is ``output_method.__name__``, which only names an attribute
    for a method declared on the class. Run Flow registers its per-selected-flow
    resolvers on the *instance*, under a name the closure itself does not carry,
    so the lookup misses; ``Component.__deepcopy__`` also rebuilds the component
    rather than copying its ``__dict__``, so the copy need not have it at all.
    Falling back to ``output_method`` then ran the component the toolkit was
    built from -- the call's arguments had been set on the copy, so the method
    that ran never saw them, the sub-flow ran with no tweak, and the tool
    answered with empty content (#15034). Bind the captured function to the copy
    instead, so the object that received the arguments is the object that runs.
    """
    local_method = getattr(component, method_name, None)
    if local_method is not None:
        return local_method
    function = getattr(output_method, "__func__", None)
    if function is None:
        return output_method
    return function.__get__(component, type(component))


def _build_output_function(
    component: Component,
    output_method: Callable,
    event_manager: EventManager | None = None,
    output_name: str = TOOL_OUTPUT_NAME,
):
    method_name = output_method.__name__
    # Capture tool_mode input names so positional args can be mapped to kwargs
    _tool_input_names = [inp.name for inp in component.inputs if getattr(inp, "tool_mode", False)]

    def output_function(*args, **kwargs):
        try:
            run_sync_auth_validation(lambda: _validate_execution_user(component))
        except Exception as exc:
            msg = "Execution user is inactive or unavailable"
            raise ToolException(msg) from exc
        # Map positional args to keyword args using tool_mode input names
        if args:
            for i, val in enumerate(args):
                if i < len(_tool_input_names) and _tool_input_names[i] not in kwargs:
                    kwargs[_tool_input_names[i]] = val
        # Create an isolated copy to prevent race conditions when this
        # tool is invoked concurrently by an agent (GitHub issue #8791)
        comp = deepcopy(component)
        # Nothing patches send_message here. Silencing the shared component leaked across
        # overlapping calls: the second call recorded the first call's no-op as the method
        # to restore, and restored it once the first call had put the real one back.
        # Suppressing the tool run's own messages is a separate change, tracked on its own.
        local_method = _resolve_local_method(comp, output_method, method_name)
        build_started = False
        result = None
        try:
            comp._ensure_code_execution_policy()  # noqa: SLF001
            if event_manager:
                event_manager.on_build_start(data={"id": comp.get_id()})
                build_started = True
            comp.set_event_manager(event_manager)
            comp.set_current_output(output_name)
            comp.set(**kwargs)
            comp.require_integration_policy()
            result = local_method()
        except Exception as e:
            logger.error(
                "Component %s failed during tool mode execution: %s",
                comp.get_id(),
                e,
                exc_info=True,
            )
            raise ToolException(str(e)) from e
        finally:
            comp.set_current_output("")
            comp.set_event_manager(None)
            if build_started and event_manager:
                event_manager.on_build_end(data={"id": comp.get_id()})

        if isinstance(result, Message):
            return result.get_text()
        if isinstance(result, Data):
            return result.data
        if isinstance(result, pd.DataFrame):
            return result
        # removing the model_dump() call here because it is not serializable
        return serialize(result)

    return output_function


def _build_output_async_function(
    component: Component,
    output_method: Callable,
    event_manager: EventManager | None = None,
    output_name: str = TOOL_OUTPUT_NAME,
):
    method_name = output_method.__name__
    # Capture tool_mode input names so positional args can be mapped to kwargs
    _tool_input_names = [inp.name for inp in component.inputs if getattr(inp, "tool_mode", False)]

    async def output_function(*args, **kwargs):
        try:
            await _validate_execution_user(component)
        except Exception as exc:
            msg = "Execution user is inactive or unavailable"
            raise ToolException(msg) from exc
        # Map positional args to keyword args using tool_mode input names
        if args:
            for i, val in enumerate(args):
                if i < len(_tool_input_names) and _tool_input_names[i] not in kwargs:
                    kwargs[_tool_input_names[i]] = val
        # Create an isolated copy to prevent race conditions when this
        # tool is invoked concurrently by an agent (GitHub issue #8791)
        comp = deepcopy(component)
        # See _build_output_function: a tool call must not patch send_message anywhere.
        local_method = _resolve_local_method(comp, output_method, method_name)
        build_started = False
        result = None
        try:
            comp._ensure_code_execution_policy()  # noqa: SLF001
            if event_manager:
                event_manager.on_build_start(data={"id": comp.get_id()})
                build_started = True
            comp.set_event_manager(event_manager)
            comp.set_current_output(output_name)
            comp.set(**kwargs)
            comp.require_integration_policy()
            result = await local_method()
        except Exception as e:
            logger.error(
                "Component %s failed during tool mode execution: %s",
                comp.get_id(),
                e,
                exc_info=True,
            )
            raise ToolException(str(e)) from e
        finally:
            comp.set_current_output("")
            comp.set_event_manager(None)
            if build_started and event_manager:
                event_manager.on_build_end(data={"id": comp.get_id()})
        if isinstance(result, Message):
            return result.get_text()
        if isinstance(result, Data):
            return result.data
        if isinstance(result, pd.DataFrame):
            return result
        # removing the model_dump() call here because it is not serializable
        return serialize(result)

    return output_function


async def _validate_execution_user(component: Component) -> None:
    from lfx.graph.graph.base import Graph
    from lfx.services.deps import get_auth_service

    graph = getattr(component, "graph", None)
    if not isinstance(graph, Graph):
        return
    auth = get_auth_service()
    if auth is not None:
        await auth.validate_execution_user(graph.user_id, principal=getattr(graph, "execution_principal", None))


def _format_tool_name(name: str):
    # format to '^[a-zA-Z0-9_-]+$'."
    # to do that we must remove all non-alphanumeric characters

    return re.sub(r"[^a-zA-Z0-9_-]", "-", name)


# Method names that carry no semantic signal about what the tool DOES. When
# a single-output component uses one of these, the LLM-facing tool name is
# derived from the component class name instead — the class name is the
# user's stated intent (e.g. ``RandomMenuItem``, ``DrinkPrice``) and is
# always more informative than ``output``/``process``. Kept narrow on
# purpose: descriptive method names (``get_forecast``, ``search_products``)
# must NOT be overridden, and multi-output components must NOT be
# collapsed to a single name (that would shadow tools).
_GENERIC_OUTPUT_METHOD_NAMES = frozenset(
    {"output", "process", "build_output", "run", "execute", "main", "handler", "build_result"}
)


def _class_name_to_tool_name(class_name: str) -> str:
    """CamelCase → snake_case, preserving acronym boundaries.

    Examples:
        RandomMenuItem  → random_menu_item
        DrinkPrice      → drink_price
        HTTPClient      → http_client
        S3Bucket        → s3_bucket
        MyXMLParser     → my_xml_parser
        Already_snake   → already_snake (passthrough)
    """
    # Insert underscore between acronym and following CamelCase word
    # ("HTTPClient" → "HTTP_Client", "MyXMLParser" → "My_XMLParser")
    step1 = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", class_name)
    # Insert underscore between lowercase/digit and uppercase
    # ("RandomMenu" → "Random_Menu", "S3Bucket" → "S3_Bucket")
    step2 = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", step1)
    return step2.lower()


def _derive_tool_name(component: Component, output_method: str, outputs: list[Output]) -> str:
    """Pick a tool name that an LLM can act on.

    Defaults to the output's method name (existing contract). Falls back to
    the snake_cased component class name only when:

    1. The method name is generic (``output``/``process``/...) — i.e. it
       carries no semantic signal.
    2. The component has exactly one tool-exposed output. Multi-output
       components keep method-derived names so each tool stays distinct.
    """
    if output_method in _GENERIC_OUTPUT_METHOD_NAMES and len(outputs) == 1:
        return _class_name_to_tool_name(type(component).__name__)
    return output_method


def _add_commands_to_tool_description(tool_description: str, commands: str):
    return f"very_time you see one of those commands {commands} run the tool. tool description is {tool_description}"


_MAX_TOOL_NAME_LENGTH = 64
_MAX_INSTANCE_SUFFIX_LENGTH = 32


def _instance_suffix(tool: BaseTool, position: int) -> str:
    """Identify the component instance a tool runs.

    Falls back to the tool's position for tools built outside
    ``ComponentToolkit``, which carry no source component.
    """
    slug = _slug(str((getattr(tool, "metadata", None) or {}).get("source_id") or ""))
    return slug[-_MAX_INSTANCE_SUFFIX_LENGTH:] if slug else str(position)


def _slug(text: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_]", "_", text).strip("_")


def _instance_label(tool: BaseTool) -> str:
    """Return the user-facing label of the copy a tool runs (node display name or catalog row label)."""
    return str((getattr(tool, "metadata", None) or {}).get("source_label") or "").strip()


def _rename_tool(tool: BaseTool, name: str) -> None:
    """Rename a tool, carrying ``tags[0]`` along.

    ``tags[0]`` is the tool's identity for the Actions metadata merge and for
    HITL gating, so the two must never drift apart.
    """
    tool.name = name
    tool.tags = [name, *(tool.tags or [])[1:]]


def disambiguate_tool_names(tools: list[BaseTool]) -> list[BaseTool]:
    """Give same-named tools from different component instances distinct names.

    ``_MAX_TOOL_NAME_LENGTH`` is the ceiling OpenAI and Anthropic enforce on a
    tool name; the instance suffix keeps a node id's unique tail.

    ``_derive_tool_name`` names a tool from its component's class and output
    method, both class-level constants. Two nodes of the same type wired as
    separate tools into one Agent therefore register under the identical name
    and the LLM cannot address them individually: every call lands on whichever
    one won the collision. A toolkit only ever sees one component, so the agent
    aggregating the connected tools is the first place the whole set is visible.

    Only names that actually collide are rewritten. A tool name is the key a
    saved flow's ``tools_metadata`` rows match on, so renaming an uncontested
    tool would discard the user's Actions-panel edits -- and drop the tool
    itself, since ``update_tools_metadata`` keeps only the tools it finds in
    that metadata.

    A clashing tool is named after its copy's label (wired node display name or
    catalog row label), and the label is added to its description, so the model
    can tell the copies apart. Copies whose labels also clash, or that have none,
    keep the instance suffix.

    Renamed tools are shallow copies so other consumers keep their original
    names, while each copy still executes against the same component instance.
    Policy checks keep the build-time name captured before the rename.
    """
    named = [(position, tool) for position, tool in enumerate(tools) if isinstance(tool, BaseTool)]
    duplicated = {name for name, count in Counter(tool.name for _, tool in named).items() if count > 1}
    if not duplicated:
        return tools

    label_counts = Counter((tool.name, _slug(_instance_label(tool))) for _, tool in named if tool.name in duplicated)
    resolved = list(tools)
    taken = {tool.name for _, tool in named}
    for position, tool in named:
        if tool.name not in duplicated:
            continue
        label = _instance_label(tool)
        label_slug = _slug(label)
        use_label = bool(label_slug) and label_counts[(tool.name, label_slug)] == 1
        suffix = label_slug[:_MAX_INSTANCE_SUFFIX_LENGTH] if use_label else _instance_suffix(tool, position + 1)
        base = _format_tool_name(tool.name)[: _MAX_TOOL_NAME_LENGTH - len(suffix) - 1]
        candidate = f"{base}_{suffix}"
        ordinal = 2
        while candidate in taken:
            candidate = f"{base[: len(base) - len(str(ordinal)) - 1]}_{suffix}_{ordinal}"
            ordinal += 1
        taken.add(candidate)
        # Outputs can be shared by multiple graph consumers. Keep renames local
        # while preserving the callable and its component execution context.
        resolved[position] = tool.model_copy()
        if use_label:
            resolved[position].description = f"{tool.description} (from {label})"
        _rename_tool(resolved[position], candidate)
    return resolved


class ComponentToolkit:
    def __init__(self, component: Component, metadata: pd.DataFrame | None = None):
        self.component = component
        self.metadata = metadata

    def _should_skip_output(self, output: Output) -> bool:
        """Determines if an output should be skipped when creating tools.

        Args:
            output (Output): The output to check.

        Returns:
            bool: True if the output should be skipped, False otherwise.

        The output will be skipped if:
        - tool_mode is False (the user opted this output out of tool exposure)
        - it is the SYNTHETIC output that ``_append_tool_to_outputs_map`` adds
          when the component is flipped to tool mode (name + method + types
          all match — those three together uniquely identify the synthetic,
          whereas matching on name alone wrongly skipped LLM-generated user
          components whose Output happened to be named ``component_as_tool``,
          producing an empty tool list — production failure 2026-05-27).
        - the output is already a Tool-typed handoff (anything in
          ``TOOL_TYPES_SET``) — wrapping a Tool in another Tool is a no-op.
        """
        if not output.tool_mode:
            return True
        # Synthetic-tool sentinel: name + method + types ALL match. Anything
        # less is a user-declared output that happens to share the name.
        is_synthetic_tool = (
            output.name == TOOL_OUTPUT_NAME
            and output.method == "to_toolkit"
            and any(tool_type in output.types for tool_type in TOOL_TYPES_SET)
        )
        if is_synthetic_tool:
            return True
        # Already-a-Tool outputs short-circuit too.
        return any(tool_type in output.types for tool_type in TOOL_TYPES_SET)

    def get_tools(
        self,
        tool_name: str | None = None,
        tool_description: str | None = None,
        callbacks: Callbacks | None = None,
        flow_mode_inputs: list[dotdict] | None = None,
    ) -> list[BaseTool]:
        from lfx.io.schema import create_input_schema, create_input_schema_from_dict

        tools = []
        # Resolve up front: tool_mode-eligible outputs gate the class-name
        # fallback below (only safe for single-output components).
        eligible_outputs = [o for o in self.component.outputs if not self._should_skip_output(o)]
        for output in eligible_outputs:
            if not output.method:
                msg = f"Output {output.name} does not have a method defined"
                raise ValueError(msg)

            output_method: Callable = getattr(self.component, output.method)
            args_schema = None
            tool_mode_inputs = [_input for _input in self.component.inputs if getattr(_input, "tool_mode", False)]
            if flow_mode_inputs:
                args_schema = create_input_schema_from_dict(
                    inputs=flow_mode_inputs,
                    param_key="flow_tweak_data",
                )
            elif tool_mode_inputs:
                args_schema = create_input_schema(tool_mode_inputs)
            elif output.required_inputs:
                inputs = [
                    self.component.get_underscore_inputs()[input_name]
                    for input_name in output.required_inputs
                    if getattr(self.component, input_name) is None
                ]
                # If any of the required inputs are not in tool mode, this means
                # that when the tool is called it will raise an error.
                # so we should raise an error here.
                # TODO: This logic might need to be improved, example if the required is an api key.
                if not all(getattr(_input, "tool_mode", False) for _input in inputs):
                    non_tool_mode_inputs = [
                        input_.name
                        for input_ in inputs
                        if not getattr(input_, "tool_mode", False) and input_.name is not None
                    ]
                    non_tool_mode_inputs_str = ", ".join(non_tool_mode_inputs)
                    msg = (
                        f"Output '{output.name}' requires inputs that are not in tool mode. "
                        f"The following inputs are not in tool mode: {non_tool_mode_inputs_str}. "
                        "Please ensure all required inputs are set to tool mode."
                    )
                    raise ValueError(msg)
                args_schema = create_input_schema(inputs)

            else:
                args_schema = create_input_schema(self.component.inputs)

            name = _derive_tool_name(self.component, f"{output.method}".strip("."), eligible_outputs)
            formatted_name = _format_tool_name(name)
            event_manager = self.component.get_event_manager()
            tool_metadata = {
                "display_name": formatted_name,
                "display_description": build_description(self.component, output),
                "source_id": self.component.get_id(),
                "source_label": getattr(self.component.get_vertex(), "display_name", None),
            }
            if asyncio.iscoroutinefunction(output_method):
                tools.append(
                    ComponentStructuredTool(
                        name=formatted_name,
                        description=build_description(self.component, output),
                        coroutine=_build_output_async_function(
                            self.component, output_method, event_manager, TOOL_OUTPUT_NAME
                        ),
                        source_component=self.component,
                        args_schema=args_schema,
                        handle_tool_error=True,
                        callbacks=callbacks,
                        tags=[formatted_name],
                        metadata=dict(tool_metadata),
                    )
                )
            else:
                tools.append(
                    ComponentStructuredTool(
                        name=formatted_name,
                        description=build_description(self.component, output),
                        func=_build_output_function(self.component, output_method, event_manager, TOOL_OUTPUT_NAME),
                        source_component=self.component,
                        args_schema=args_schema,
                        handle_tool_error=True,
                        callbacks=callbacks,
                        tags=[formatted_name],
                        metadata=dict(tool_metadata),
                    )
                )
        if len(tools) == 1 and (tool_name or tool_description):
            tool = tools[0]
            tool.name = _format_tool_name(str(tool_name)) or tool.name
            tool.description = tool_description or tool.description
            tool.tags = [tool.name]
        elif (tool_name or tool_description) and (flow_mode_inputs or len(tools) > 1):
            for tool in tools:
                tool.name = _format_tool_name(str(tool_name) + "_" + str(tool.name)) or tool.name
                # Only prepend an explicit tool_description. Without one, keep the
                # output-derived description so it stays equal to display_description
                # and the Actions-panel merge logic can detect real user edits.
                if tool_description:
                    tool.description = f"{tool_description} Output details: {tool.description}"
                tool.tags = [tool.name]
        for tool in tools:
            tool.capture_policy()
        return tools

    def get_tools_metadata_dictionary(self) -> dict:
        if isinstance(self.metadata, pd.DataFrame):
            try:
                return {
                    record["tags"][0]: record
                    for record in self.metadata.to_dict(orient="records")
                    if record.get("tags")
                }
            except (KeyError, IndexError) as e:
                msg = "Error processing metadata records: " + str(e)
                raise ValueError(msg) from e
        return {}

    def update_tools_metadata(
        self,
        tools: list[BaseTool | StructuredTool],
    ) -> list[BaseTool]:
        # update the tool_name and description according to the name and secriotion mentioned in the list
        if isinstance(self.metadata, pd.DataFrame):
            metadata_dict = self.get_tools_metadata_dictionary()
            filtered_tools = []
            for candidate in tools:
                if isinstance(candidate, StructuredTool | BaseTool) and candidate.tags:
                    tool = candidate.model_copy()
                    tool.metadata = dict(tool.metadata or {})
                    try:
                        tag = tool.tags[0]
                    except IndexError:
                        msg = "Tool tags cannot be empty."
                        raise ValueError(msg) from None
                    if tag in metadata_dict:
                        tool_metadata = metadata_dict[tag]
                        # Only include tools with status=True
                        if tool_metadata.get("status", True):
                            tool.name = tool_metadata.get("name", tool.name)
                            tool.description = tool_metadata.get("description", tool.description)
                            # Carry the per-action HITL decisions onto the tool so the
                            # agent gates exactly what the user selected (LE-1447).
                            if tool.metadata is None:
                                tool.metadata = {}
                            tool.metadata["approval_actions"] = tool_metadata.get("approval_actions") or []
                            if isinstance(tool, ComponentStructuredTool):
                                tool.capture_policy()
                            if tool_metadata.get("commands"):
                                tool.description = _add_commands_to_tool_description(
                                    tool.description, tool_metadata.get("commands")
                                )
                            filtered_tools.append(tool)
                else:
                    msg = f"Expected a StructuredTool or BaseTool, got {type(candidate)}"
                    raise TypeError(msg)
            return self.protect_tools(filtered_tools)
        return self.protect_tools(tools)

    def protect_tools(self, tools: list[BaseTool]) -> list[BaseTool]:
        from lfx.base.tools.policy_tool import PolicyCheckedTool

        protected = []
        for tool in tools:
            if isinstance(tool, ComponentStructuredTool):
                tool.bind_component(self.component)
                protected.append(tool)
                continue
            checker = ComponentStructuredTool(
                name=tool.name,
                description=tool.description,
                args_schema=tool.args_schema or tool.get_input_schema(),
                source_component=self.component,
                tags=list(tool.tags or []),
                metadata=dict(tool.metadata or {}),
            )
            checker.capture_policy()
            if isinstance(tool, PolicyCheckedTool):
                protected.append(tool.with_policy(checker.validate_runtime_authorization))
            else:
                protected.append(PolicyCheckedTool(tool, checker.validate_runtime_authorization))
        return protected
