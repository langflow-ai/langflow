from __future__ import annotations

import ast
import asyncio
import inspect
import logging
from collections.abc import AsyncIterator, Iterator, Mapping
from contextlib import aclosing
from copy import deepcopy
from enum import Enum
from functools import WRAPPER_ASSIGNMENTS, update_wrapper
from pathlib import Path
from textwrap import dedent
from types import FunctionType
from typing import TYPE_CHECKING, Any, ClassVar, NamedTuple
from uuid import UUID

import nanoid
import pandas as pd
import yaml
from langchain_core.messages import BaseMessage
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, ValidationError

from lfx.base.tools.constants import (
    TOOL_OUTPUT_DISPLAY_NAME,
    TOOL_OUTPUT_NAME,
    TOOLS_METADATA_INFO,
    TOOLS_METADATA_INPUT_NAME,
)
from lfx.custom.annotation_validation import (
    resolve_method_return_annotation,
)
from lfx.custom.custom_component.input_names import ensure_inputs_not_shadowed_by_methods
from lfx.custom.tree_visitor import RequiredInputsVisitor
from lfx.events.event_manager import emit_token
from lfx.exceptions.component import StreamingError
from lfx.field_typing import Tool  # noqa: TC001

# Lazy imports avoid circular deps: create_state_model (lfx.graph.state.model),
# has_chat_output (lfx.graph.utils).
from lfx.helpers.custom import format_type
from lfx.log.logger import redact_keys
from lfx.mcp.redact import is_sensitive_field
from lfx.memory import astore_message, aupdate_messages, delete_message
from lfx.schema.artifact import get_artifact_type, post_process_raw
from lfx.schema.data import Data
from lfx.schema.log import Log
from lfx.schema.message import ErrorMessage, Message
from lfx.schema.properties import Source, Usage
from lfx.schema.token_usage import accumulate_usage, extract_usage_from_chunk
from lfx.serialization.serialization import serialize
from lfx.template.field.base import UNDEFINED, Input, Output
from lfx.template.frontend_node.custom_components import ComponentFrontendNode
from lfx.utils.async_helpers import async_delegate_target, run_until_complete
from lfx.utils.secrets import is_secret_name, is_secret_value, normalized_secret_name, unwrap_secret_value
from lfx.utils.util import find_closest_match

from .custom_component import CustomComponent

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from lfx.base.tools.component_tool import ComponentToolkit
    from lfx.events.event_manager import EventManager
    from lfx.graph.edge.schema import EdgeData
    from lfx.graph.vertex.base import Vertex
    from lfx.inputs.inputs import InputTypes
    from lfx.integrations.models import CredentialLease
    from lfx.schema.dataframe import DataFrame
    from lfx.schema.log import LoggableType
    from lfx.services.model_provider_policy import ModelProviderPolicyPurpose


logger = logging.getLogger(__name__)

_ComponentToolkit = None


def get_component_toolkit():
    global _ComponentToolkit  # noqa: PLW0603
    if _ComponentToolkit is None:
        from lfx.base.tools.component_tool import ComponentToolkit

        _ComponentToolkit = ComponentToolkit
    return _ComponentToolkit


BACKWARDS_COMPATIBLE_ATTRIBUTES = ["user_id", "vertex", "tracing_service"]
CONFIG_ATTRIBUTES = ["_display_name", "_description", "_icon", "_name", "_metadata"]


def _wrap_if_secret(input_obj: Any, value: Any) -> Any:
    """Return the runtime value for an input, preserving string compatibility.

    Credential variables arrive as SecretStr and non-password inputs reject them
    during validation. Password inputs keep their runtime string contract, so
    existing component code can pass self.api_key to provider clients without
    unwrapping every call site.
    """
    if input_obj is not None and getattr(input_obj, "password", False):
        return unwrap_secret_value(value)
    return value


def _mask_secret_value(value: Any) -> Any:
    if is_secret_value(value):
        return str(value)
    return value


def _is_credential_header(name: Any) -> bool:
    name = str(name).strip()
    # Mask every header flow export nulls (is_secret_name). The log redaction list, with the keys an
    # operator adds through LANGFLOW_LOG_REDACT_KEYS, and the field check in lfx.mcp.redact also
    # catch names export keeps, such as auth, X-APIKey, X-PassWord and X-RapidAPIKey, which reads
    # as x_rapid_apikey once normalized.
    return (
        is_secret_name(name)
        or name.lower() in redact_keys()
        or is_sensitive_field(name)
        or is_sensitive_field(normalized_secret_name(name))
    )


def _mask_credential_headers(value: Any) -> Any:
    """Mask credential header values in a header dict or key/value rows, keeping header names.

    Values under other names are searched too, so a credential header nested in them is masked.
    """
    if isinstance(value, list):
        return [_mask_credential_headers(row) for row in value]
    if isinstance(value, Data):
        return value.model_copy(update={"data": _mask_credential_headers(value.data)})
    if not isinstance(value, dict):
        return _mask_secret_value(value)
    if "key" in value and "value" in value:
        masked = "**********" if _is_credential_header(value["key"]) else _mask_credential_headers(value["value"])
        return {**value, "value": masked}
    return {
        name: "**********" if _is_credential_header(name) else _mask_credential_headers(item)
        for name, item in value.items()
    }


def _header_cells(value: Any) -> Iterator[tuple[Any, Any]]:
    """Yield (name, value) for each header in a header dict or key/value rows, including rows in Data."""
    if isinstance(value, list):
        for row in value:
            yield from _header_cells(row)
    elif isinstance(value, Data):
        yield from _header_cells(value.data)
    elif isinstance(value, dict):
        yield from [(value["key"], value["value"])] if "key" in value and "value" in value else value.items()


def _credential_header_values(value: Any) -> list[Any]:
    """Return the header values _mask_credential_headers masks, including ones nested under other names."""
    return [
        text
        for name, item in _header_cells(value)
        for text in ([item] if _is_credential_header(name) else _credential_header_values(item))
    ]


def _get_trace_secret_texts(input_: Any) -> list[str]:
    """Return an input's credential-named header and MCP env values, so trace outputs and logs hide them.

    AUTH and CONNECTION values are left out. In-tree they hold status words, redirect URLs and toolkit
    names, which masking as substrings would garble, and trace inputs already mask them whole.
    """
    from lfx.inputs.input_mixin import FieldTypes

    value = getattr(input_, "value", None)
    if getattr(input_, "field_type", None) == FieldTypes.MCP:
        # Credential-named env and header entries only, by the header-input rule. The server name,
        # command, url, args and ordinary entries such as PORT stay visible.
        config = value.get("config") if isinstance(value, dict) else None
        if not isinstance(config, dict):
            return []
        env = config.get("env") if isinstance(config.get("env"), dict) else {}
        cells = [*env.items(), *_header_cells(config.get("headers"))]
        texts = [item for name, item in cells if _is_credential_header(name)]
    elif "header" in input_.name.lower():
        texts = _credential_header_values(value)
    else:
        return []
    return [text for text in map(unwrap_secret_value, texts) if isinstance(text, str) and text]


def _get_secret_text(input_obj: Any, value: Any) -> str | None:
    if input_obj is None or not getattr(input_obj, "password", False):
        return None
    value = unwrap_secret_value(value)
    return value if isinstance(value, str) and value else None


def _fallback_default(input_obj: Any) -> Any:
    """Return the value an input carries when the stored template omits it.

    A falsy value only survives when the component author declared it. Inputs that never
    got an explicit value inherit ``BaseInputMixin.value = ""``, which is a placeholder and
    not a real default: an unconnected HandleInput/DataFrameInput must stay ``None`` so
    consumers keep reading it as "nothing supplied".
    """
    if "value" in getattr(input_obj, "model_fields_set", ()):
        return input_obj.value
    return input_obj.value or None


_IMMUTABLE_ATOM_TYPES = (str, int, float, bool, bytes, type(None))


def _fast_copy_value(value: Any) -> Any:
    """Cheaply deep-copy common definition-field values, falling back to ``deepcopy``."""
    vtype = type(value)
    if vtype in _IMMUTABLE_ATOM_TYPES or isinstance(value, Enum):
        return value
    if vtype is list:
        return [_fast_copy_value(item) for item in value]
    if vtype is dict:
        return {key: _fast_copy_value(val) for key, val in value.items()}
    if vtype is tuple:
        return tuple(_fast_copy_value(item) for item in value)
    if vtype is set:
        return {_fast_copy_value(item) for item in value}
    if isinstance(value, BaseModel):
        return _structural_copy_model(value)
    return deepcopy(value)


def _structural_copy_model(model: BaseModel) -> Any:
    """Structurally copy a Pydantic BaseModel without generic ``copy.deepcopy`` dispatch.

    Preserves ``__pydantic_fields_set__``, ``__pydantic_extra__``, and
    ``__pydantic_private__``. Falls back to ``model.model_copy(deep=True)`` for
    subclasses that override ``__deepcopy__``.
    """
    cls = type(model)
    if cls.__deepcopy__ is not BaseModel.__deepcopy__:
        return deepcopy(model)

    copied = cls.__new__(cls)
    object.__setattr__(copied, "__dict__", {key: _fast_copy_value(val) for key, val in model.__dict__.items()})
    object.__setattr__(copied, "__pydantic_fields_set__", set(model.__pydantic_fields_set__))
    extra = model.__pydantic_extra__
    object.__setattr__(
        copied,
        "__pydantic_extra__",
        {key: _fast_copy_value(val) for key, val in extra.items()} if extra is not None else None,
    )
    private = model.__pydantic_private__
    object.__setattr__(
        copied,
        "__pydantic_private__",
        {key: _fast_copy_value(val) for key, val in private.items()} if private is not None else None,
    )
    return copied


def _copy_definition(item: Any) -> Any:
    if isinstance(item, BaseModel):
        return _structural_copy_model(item)
    return deepcopy(item)


def _copy_component_template(items: list[Any]) -> list[Any]:
    return [_copy_definition(item) for item in items]


def check_model_provider_policy(method):
    """Apply the shared standalone gate to direct model-builder calls."""
    from lfx.services.model_provider_policy import ModelProviderPolicyPurpose

    if inspect.iscoroutinefunction(method):

        async def checked_async(self, *args, **kwargs):
            await self.arequire_model_provider_policy(ModelProviderPolicyPurpose.USE)
            return await method(self, *args, **kwargs)

        wrapper = checked_async

    else:

        def checked(self, *args, **kwargs):
            self.require_model_provider_policy(ModelProviderPolicyPurpose.USE)
            return method(self, *args, **kwargs)

        wrapper = checked

    # Return annotations resolve against the original provider module. Keep
    # deferred annotations lazy so wrapping a builder cannot execute them.
    wrapper = FunctionType(wrapper.__code__, method.__globals__, closure=wrapper.__closure__)
    update_wrapper(wrapper, method, assigned=tuple(name for name in WRAPPER_ASSIGNMENTS if name != "__annotations__"))
    if annotator := getattr(method, "__annotate__", None):
        wrapper.__annotate__ = annotator
    else:
        wrapper.__annotations__ = method.__annotations__
    return wrapper


class PlaceholderGraph(NamedTuple):
    """A placeholder graph structure for components, providing backwards compatibility.

    and enabling component execution without a full graph object.

    This lightweight structure contains essential information typically found in a complete graph,
    allowing components to function in isolation or in simplified contexts.

    Attributes:
        flow_id (str | None): Unique identifier for the flow, if applicable.
        user_id (str | None): Identifier of the user associated with the flow, if any.
        session_id (str | None): Identifier for the current session, if applicable.
        run_id (str | None): Identifier for the current graph run, if applicable.
        context (dict): Additional contextual information for the component's execution.
        flow_name (str | None): Name of the flow, if available.
    """

    flow_id: str | None
    user_id: str | None
    session_id: str | None
    run_id: str | None
    context: dict
    flow_name: str | None

    def get_vertex_neighbors(self, _vertex) -> dict:
        """Returns an empty dictionary since PlaceholderGraph has no edges or neighbors.

        This method exists for compatibility with real Graph objects, allowing components
        to check graph connectivity even when running in isolation (e.g., in tests).

        Args:
            _vertex: The vertex to check neighbors for (ignored in placeholder context).

        Returns:
            An empty dictionary, indicating no neighbors exist.
        """
        return {}


class Component(CustomComponent):
    # An explicit promise by each concrete component author, not inherited approval.
    # Supported components have static dependencies and materialized outputs, do not
    # mutate graph scheduling/shared branch state, and own/await all their work.
    supports_dependency_ready_scheduling: ClassVar[bool] = False
    inputs: list[InputTypes] = []
    outputs: list[Output] = []
    selected_output: str | None = None
    code_class_base_inheritance: ClassVar[str] = "Component"

    def __init_subclass__(cls, **kwargs):
        """Protect direct builders, including saved nodes with explicit provider IDs."""
        super().__init_subclass__(**kwargs)
        for name in ("build_model", "build_embeddings"):
            if method := cls.__dict__.get(name):
                setattr(cls, name, check_model_provider_policy(method))

    def __init__(self, **kwargs) -> None:
        self.inputs = _copy_component_template(getattr(self.__class__, "inputs", []))
        self.outputs = _copy_component_template(getattr(self.__class__, "outputs", []))

        # Initialize instance-specific attributes first
        if overlap := self._there_is_overlap_in_inputs_and_outputs():
            msg = f"Inputs and outputs have overlapping names: {overlap}"
            raise ValueError(msg)
        ensure_inputs_not_shadowed_by_methods(type(self), self.inputs)
        self._output_logs: dict[str, list[Log]] = {}
        self._current_output: str = ""
        self._metadata: dict = {}
        self._ctx: dict = {}
        self._code: str | None = None
        self._logs: list[Log] = []

        # Initialize component-specific collections
        self._inputs: dict[str, InputTypes] = {}
        self._outputs_map: dict[str, Output] = {}
        self._results: dict[str, Any] = {}
        self._attributes: dict[str, Any] = {}
        self._secret_values: set[str] = set()
        self._edges: list[EdgeData] = []
        self._components: list[Component] = []
        self._event_manager: EventManager | None = None
        self._token_usage: Usage | None = None
        self._state_model = None
        self._telemetry_input_values: dict[str, Any] | None = None

        # Process input kwargs
        inputs = {}
        config = {}
        for key, value in kwargs.items():
            if key.startswith("_"):
                config[key] = value
            elif key in CONFIG_ATTRIBUTES:
                config[key[1:]] = value
            else:
                inputs[key] = value

        self._parameters = inputs or {}
        self.set_attributes(self._parameters)

        # Store original inputs and config for reference
        self.__inputs = inputs
        self.__config = config or {}

        # Add unique ID if not provided
        if "_id" not in self.__config:
            self.__config |= {"_id": f"{self.__class__.__name__}-{nanoid.generate(size=5)}"}

        # Initialize base class
        super().__init__(**self.__config)

        # Post-initialization setup
        if hasattr(self, "_trace_type"):
            self.trace_type = self._trace_type
        if not hasattr(self, "trace_type"):
            self.trace_type = "chain"

        # Setup inputs and outputs
        self.reset_all_output_values()
        if self.inputs is not None:
            self.map_inputs(self.inputs)
        self.map_outputs()

        # Final setup
        self._set_output_types(list(self._outputs_map.values()))
        self.set_class_code()

    @classmethod
    def get_base_inputs(cls):
        if not hasattr(cls, "_base_inputs"):
            return []
        return cls._base_inputs

    @classmethod
    def get_base_outputs(cls):
        if not hasattr(cls, "_base_outputs"):
            return []
        return cls._base_outputs

    def get_results(self) -> dict[str, Any]:
        return self._results

    def get_artifacts(self) -> dict[str, Any]:
        return self._artifacts

    def get_event_manager(self) -> EventManager | None:
        return self._event_manager

    def get_undesrcore_inputs(self) -> dict[str, InputTypes]:
        return self._inputs

    def get_id(self) -> str:
        return self._id

    def set_id(self, id_: str) -> None:
        self._id = id_

    def get_edges(self) -> list[EdgeData]:
        return self._edges

    def get_components(self) -> list[Component]:
        return self._components

    def get_outputs_map(self) -> dict[str, Output]:
        return self._outputs_map

    def get_output_logs(self) -> dict[str, Any]:
        return self._output_logs

    def get_logs(self) -> list[Log]:
        """Return the current list of logs for this component."""
        return self._logs

    def _build_source(self, id_: str | None, display_name: str | None, source: str | None) -> Source:
        source_dict = {}
        if id_:
            source_dict["id"] = id_
        if display_name:
            source_dict["display_name"] = display_name
        if source:
            # Handle case where source is a ChatOpenAI and other models objects
            if hasattr(source, "model_name"):
                source_dict["source"] = source.model_name
            elif hasattr(source, "model"):
                source_dict["source"] = str(source.model)
            else:
                source_dict["source"] = str(source)
        return Source(**source_dict)

    def get_incoming_edge_by_target_param(self, target_param: str) -> str | None:
        """Get the source vertex ID for an incoming edge that targets a specific parameter.

        This method delegates to the underlying vertex to find an incoming edge that connects
        to the specified target parameter.

        Args:
            target_param (str): The name of the target parameter to find an incoming edge for

        Returns:
            str | None: The ID of the source vertex if an incoming edge is found, None otherwise
        """
        if self._vertex is None:
            msg = "Vertex not found. Please build the graph first."
            raise ValueError(msg)
        return self._vertex.get_incoming_edge_by_target_param(target_param)

    @property
    def enabled_tools(self) -> list[str] | None:
        """Dynamically determine which tools should be enabled.

        This property can be overridden by subclasses to provide custom tool filtering.
        By default, it returns None, which means all tools are enabled.

        Returns:
            list[str] | None: List of tool names or tags to enable, or None to enable all tools.
        """
        # Default implementation returns None (all tools enabled)
        # Subclasses can override this to provide custom filtering
        return None

    def _there_is_overlap_in_inputs_and_outputs(self) -> set[str]:
        """Check the `.name` of inputs and outputs to see if there is overlap.

        Returns:
            set[str]: Set of names that overlap between inputs and outputs.
        """
        # Create sets of input and output names for O(1) lookup
        input_names = {input_.name for input_ in self.inputs if input_.name is not None}
        output_names = {output.name for output in self.outputs}

        # Return the intersection of the sets
        return input_names & output_names

    def get_base_args(self):
        """Get the base arguments required for component initialization.

        Returns:
            dict: A dictionary containing the base arguments:
                - _user_id: The ID of the current user
                - _session_id: The ID of the current session
                - _tracing_service: The tracing service instance for logging/monitoring
        """
        return {
            "_user_id": self.user_id,
            "_session_id": self.graph.session_id,
            "_tracing_service": self.tracing_service,
        }

    @property
    def ctx(self):
        if not hasattr(self, "graph") or self.graph is None:
            msg = "Graph not found. Please build the graph first."
            raise ValueError(msg)
        return self.graph.context

    def add_to_ctx(self, key: str, value: Any, *, overwrite: bool = False) -> None:
        """Add a key-value pair to the context.

        Args:
            key (str): The key to add.
            value (Any): The value to associate with the key.
            overwrite (bool, optional): Whether to overwrite the existing value. Defaults to False.

        Raises:
            ValueError: If the graph is not built.
        """
        if not hasattr(self, "graph") or self.graph is None:
            msg = "Graph not found. Please build the graph first."
            raise ValueError(msg)
        if key in self.graph.context and not overwrite:
            msg = f"Key {key} already exists in context. Set overwrite=True to overwrite."
            raise ValueError(msg)
        self.graph.context.update({key: value})

    def update_ctx(self, value_dict: dict[str, Any]) -> None:
        """Update the context with a dictionary of values.

        Args:
            value_dict (dict[str, Any]): The dictionary of values to update.

        Raises:
            ValueError: If the graph is not built.
        """
        if not hasattr(self, "graph") or self.graph is None:
            msg = "Graph not found. Please build the graph first."
            raise ValueError(msg)
        if not isinstance(value_dict, dict):
            msg = "Value dict must be a dictionary"
            raise TypeError(msg)

        self.graph.context.update(value_dict)

    def _pre_run_setup(self):
        pass

    def set_event_manager(self, event_manager: EventManager | None = None) -> None:
        self._event_manager = event_manager

    def set_current_output(self, output_name: str) -> None:
        self._current_output = output_name

    def reset_all_output_values(self) -> None:
        """Reset all output values to UNDEFINED."""
        if isinstance(self._outputs_map, dict):
            for output in self._outputs_map.values():
                output.value = UNDEFINED

    def _build_state_model(self):
        if self._state_model:
            return self._state_model
        name = self.name or self.__class__.__name__
        model_name = f"{name}StateModel"
        fields = {}
        for output in self._outputs_map.values():
            fields[output.name] = getattr(self, output.method)
        # Lazy import to avoid circular dependency
        from lfx.graph.state.model import create_state_model

        self._state_model = create_state_model(model_name=model_name, **fields)
        return self._state_model

    def get_state_model_instance_getter(self):
        state_model = self._build_state_model()

        def _instance_getter(_):
            return state_model()

        _instance_getter.__annotations__["return"] = state_model
        return _instance_getter

    def __deepcopy__(self, memo: dict) -> Component:
        if id(self) in memo:
            return memo[id(self)]
        # Shallow-copy config/inputs (mangled names) — they may hold non-picklable services
        # (e.g. _tracing_service's ServiceManager with a threading.RLock).
        config = getattr(self, "_Component__config", {})
        inputs_raw = getattr(self, "_Component__inputs", {})

        kwargs = dict(config)
        kwargs.update(inputs_raw)
        new_component = type(self)(**kwargs)
        # Register in memo before the recursive deepcopy calls so reference cycles
        # (e.g. components linked through _components) resolve to this same copy.
        memo[id(self)] = new_component
        new_component._code = self._code
        # Deep-copy so each graph_copy has independent Output objects; a shallow copy
        # shares cached output.value across concurrent requests (first result leaks to all).
        try:
            new_component._outputs_map = deepcopy(self._outputs_map, memo)
        except Exception:  # noqa: BLE001
            # Why: an output.value can hold a non-deepcopyable object (e.g. a Langfuse
            # handler whose __new__ needs kw-only args); without this every tool call fails.
            logger.warning(
                "deepcopy failed for _outputs_map on %s — falling back to per-output safe copy",
                type(self).__name__,
                exc_info=True,
            )
            new_outputs_map = {}
            for k, output in self._outputs_map.items():
                # Fresh memo per output: the failed outer deepcopy poisoned the shared memo with a
                # partial copy of output.__dict__, so reusing it would return an Output missing ``value``.
                try:
                    copied = deepcopy(output)
                except Exception:  # noqa: BLE001
                    copied = output.model_copy()
                    try:
                        copied.value = deepcopy(output.value)
                    except Exception:  # noqa: BLE001
                        copied.value = output.value
                new_outputs_map[k] = copied
            new_component._outputs_map = new_outputs_map

        # Safe deepcopy of inputs
        new_inputs = {}
        for k, v in self._inputs.items():
            try:
                # Attempt to deepcopy the entire input object
                new_inputs[k] = deepcopy(v, memo)
            except Exception:  # noqa: BLE001
                # If deepcopy fails (e.g. due to RLock), handle the value carefully.
                # Pydantic's model_copy(deep=False) creates a shallow copy.
                logger.warning(
                    "deepcopy failed for input '%s' on %s — falling back to shallow copy",
                    k,
                    type(self).__name__,
                    exc_info=True,
                )
                input_copy = v.model_copy()
                try:
                    input_copy.value = deepcopy(v.value, memo)
                except Exception:  # noqa: BLE001
                    # Keep the original value (shallow copy) if it can't be deepcopied.
                    # WARNING: this shares a mutable reference between original and copy.
                    logger.warning(
                        "deepcopy failed for input '%s'.value on %s — sharing mutable reference",
                        k,
                        type(self).__name__,
                        exc_info=True,
                    )
                    input_copy.value = v.value
                new_inputs[k] = input_copy

        new_component._inputs = new_inputs
        # Deep-copy so each graph_copy has independent component instances; shallow copies
        # shared intermediate components (e.g. the LLM node) and crossed concurrent responses.
        new_component._edges = deepcopy(self._edges, memo)
        new_component._components = deepcopy(self._components, memo)
        new_component._parameters = dict(self._parameters)
        new_component._attributes = dict(self._attributes)
        new_component._output_logs = self._output_logs
        new_component._logs = self._logs  # type: ignore[attr-defined]
        return new_component

    def set_class_code(self) -> None:
        # Get the source code of the calling class
        if self._code:
            return
        try:
            module = inspect.getmodule(self.__class__)
            if module is None:
                # Fallback when ``inspect.getmodule`` returns None (swapped/dropped
                # ``sys.modules`` key, e.g. mid-reload): read the class file directly.
                try:
                    class_code = Path(inspect.getfile(self.__class__)).read_text(encoding="utf-8")
                except (OSError, TypeError) as inner:
                    msg = f"Could not find module for class {self.__class__.__name__!r}"
                    raise ValueError(msg) from inner
            else:
                class_code = inspect.getsource(module)
            self._code = class_code
        except (OSError, TypeError) as e:
            msg = f"Could not find source code for {self.__class__.__name__}"
            raise ValueError(msg) from e

    def set(self, **kwargs):
        """Connects the component to other components or sets parameters and attributes.

        Args:
            **kwargs: Keyword arguments representing the connections, parameters, and attributes.

        Returns:
            None

        Raises:
            KeyError: If the specified input name does not exist.
        """
        for key, value in kwargs.items():
            self._process_connection_or_parameters(key, value)
        return self

    def list_inputs(self):
        """Returns a list of input names."""
        return [_input.name for _input in self.inputs]

    def list_outputs(self):
        """Returns a list of output names."""
        return [_output.name for _output in self._outputs_map.values()]

    async def run(self):
        """Executes the component's logic and returns the result.

        Returns:
            The result of executing the component's logic.
        """
        return await self._run()

    def set_vertex(self, vertex: Vertex) -> None:
        """Sets the vertex for the component.

        Args:
            vertex (Vertex): The vertex to set.

        Returns:
            None
        """
        self._vertex = vertex

    def get_input(self, name: str) -> Any:
        """Retrieves the value of the input with the specified name.

        Args:
            name (str): The name of the input.

        Returns:
            Any: The value of the input.

        Raises:
            ValueError: If the input with the specified name is not found.
        """
        if name in self._inputs:
            return self._inputs[name]
        msg = f"Input {name} not found in {self.__class__.__name__}"
        raise ValueError(msg)

    def resolve_connection(self, field_name: str) -> CredentialLease:
        """Create a lazy credential lease for a declared connection-reference input."""
        from lfx.inputs.inputs import ConnectionRefInput
        from lfx.integrations.models import ConnectionRef, ConnectionResolutionRequest, CredentialLease
        from lfx.services.authorization.base import ExecutionPrincipal
        from lfx.services.deps import get_connection_resolver

        input_model = self._inputs.get(field_name)
        if not isinstance(input_model, ConnectionRefInput):
            msg = f"Input {field_name!r} is not a ConnectionRefInput"
            raise TypeError(msg)
        value = getattr(self, field_name, input_model.value)
        ref = ConnectionRef.parse(value)
        if ref.provider != input_model.provider:
            msg = (
                f"Connection reference provider {ref.provider!r} does not match "
                f"declared provider {input_model.provider!r}"
            )
            raise ValueError(msg)
        graph = getattr(self, "graph", None)
        principal = getattr(graph, "execution_principal", ExecutionPrincipal.unknown())
        if self.get_vertex() is None:
            from lfx.integrations.configuration import current_connection_configuration_principal

            principal = current_connection_configuration_principal() or principal
        # Refuse before a lease exists: no credential is minted, decrypted, or
        # refreshed for a provider or action the deployment policy denies.
        capability_ids = self._require_integration_policy_for_input(input_model)
        required_scopes = set(input_model.required_scopes)
        inputs = {name: getattr(self, name, model.value) for name, model in self._inputs.items()}
        required_scopes.update(
            requirement.scope
            for requirement in input_model.conditional_scopes
            if requirement.condition.is_active(inputs)
        )
        run_id = getattr(graph, "_run_id", None)
        request = ConnectionResolutionRequest(
            ref=ref,
            principal=principal,
            required_scopes=frozenset(required_scopes),
            capability_ids=frozenset(capability_ids),
            component_id=self.get_id(),
            flow_id=str(graph.flow_id) if graph is not None and graph.flow_id is not None else None,
            run_id=str(run_id) if run_id else None,
        )
        return CredentialLease(get_connection_resolver(), request)

    def get_output(self, name: str) -> Any:
        """Retrieves the output with the specified name.

        Args:
            name (str): The name of the output to retrieve.

        Returns:
            Any: The output value.

        Raises:
            ValueError: If the output with the specified name is not found.
        """
        if name in self._outputs_map:
            return self._outputs_map[name]
        msg = f"Output {name} not found in {self.__class__.__name__}"
        raise ValueError(msg)

    def set_on_output(self, name: str, **kwargs) -> None:
        output = self.get_output(name)
        for key, value in kwargs.items():
            if not hasattr(output, key):
                msg = f"Output {name} does not have a method {key}"
                raise ValueError(msg)
            setattr(output, key, value)

    def set_output_value(self, name: str, value: Any) -> None:
        if name in self._outputs_map:
            self._outputs_map[name].value = value
        else:
            msg = f"Output {name} not found in {self.__class__.__name__}"
            raise ValueError(msg)

    def map_outputs(self) -> None:
        """Maps the given list of outputs to the component.

        Args:
            outputs (List[Output]): The list of outputs to be mapped.

        Raises:
            ValueError: If the output name is None.

        Returns:
            None
        """
        # override outputs (generated from the class code) with vertex outputs
        # if they exist (generated from the frontend)
        outputs = []
        if self._vertex and self._vertex.outputs:
            for output in self._vertex.outputs:
                try:
                    output_ = Output(**output)
                    outputs.append(output_)
                except ValidationError as e:
                    msg = f"Invalid output: {e}"
                    raise ValueError(msg) from e
        else:
            outputs = self.outputs
        for output in outputs:
            if output.name is None:
                msg = "Output name cannot be None."
                raise ValueError(msg)
            # Structural copy is required to avoid modifying the original component;
            # allows each instance of each component to modify its own output
            self._outputs_map[output.name] = _copy_definition(output)

    def map_inputs(self, inputs: list[InputTypes]) -> None:
        """Maps the given inputs to the component.

        Args:
            inputs (List[InputTypes]): A list of InputTypes objects representing the inputs.

        Raises:
            ValueError: If the input name is None.

        """
        telemetry_values = {}

        for input_ in inputs:
            if input_.name is None:
                msg = self.build_component_error_message("Input name cannot be None")
                raise ValueError(msg)
            try:
                self._inputs[input_.name] = _copy_definition(input_)
            except TypeError:
                self._inputs[input_.name] = input_

            # Build telemetry data during existing iteration (no performance impact)
            if self._should_track_input(input_):
                telemetry_values[input_.name] = serialize(input_.value)

        # Cache for later O(1) retrieval
        self._telemetry_input_values = telemetry_values or None

    def _should_track_input(self, input_obj: InputTypes) -> bool:
        """Check if input should be tracked in telemetry."""
        from lfx.inputs.input_mixin import SENSITIVE_FIELD_TYPES

        # Respect opt-in flag (default: False for privacy)
        if not getattr(input_obj, "track_in_telemetry", False):
            return False
        # Auto-exclude sensitive field types
        return not (hasattr(input_obj, "field_type") and input_obj.field_type in SENSITIVE_FIELD_TYPES)

    def get_telemetry_input_values(self) -> dict[str, Any] | None:
        """Get cached telemetry input values. O(1) lookup, no iteration."""
        # Return all values including descriptive strings and None
        return self._telemetry_input_values or None

    def validate(self, params: dict) -> None:
        """Validates the component parameters.

        Args:
            params (dict): A dictionary containing the component parameters.

        Raises:
            ValueError: If the inputs are not valid.
            ValueError: If the outputs are not valid.
        """
        self._validate_inputs(params)
        self._validate_outputs()

    def migrate_saved_node(self, saved_node: dict[str, Any]) -> dict[str, Any]:
        """Return the saved node's upgrade values without mutating the original node."""
        return saved_node

    async def run_and_validate_update_outputs(self, frontend_node: dict, field_name: str, field_value: Any):
        if inspect.iscoroutinefunction(self.update_outputs):
            frontend_node = await self.update_outputs(frontend_node, field_name, field_value)
        else:
            frontend_node = self.update_outputs(frontend_node, field_name, field_value)
        if field_name == "tool_mode" or frontend_node.get("tool_mode"):
            is_tool_mode = field_value or frontend_node.get("tool_mode")
            frontend_node["outputs"] = [self._build_tool_output()] if is_tool_mode else frontend_node["outputs"]
            if is_tool_mode:
                frontend_node.setdefault("template", {})
                frontend_node["tool_mode"] = True
                tools_metadata_input = await self._build_tools_metadata_input()
                frontend_node["template"][TOOLS_METADATA_INPUT_NAME] = tools_metadata_input.to_dict()
                self._append_tool_to_outputs_map()
            elif "template" in frontend_node:
                frontend_node["template"].pop(TOOLS_METADATA_INPUT_NAME, None)
        self.tools_metadata = frontend_node.get("template", {}).get(TOOLS_METADATA_INPUT_NAME, {}).get("value")
        return self._validate_frontend_node(frontend_node)

    def _validate_frontend_node(self, frontend_node: dict):
        # Check if all outputs are either Output or a valid Output model
        for index, output in enumerate(frontend_node["outputs"]):
            if isinstance(output, dict):
                try:
                    output_ = Output(**output)
                    self._set_output_return_type(output_)
                    output_dict = output_.model_dump()
                except ValidationError as e:
                    msg = f"Invalid output: {e}"
                    raise ValueError(msg) from e
            elif isinstance(output, Output):
                # we need to serialize it
                self._set_output_return_type(output)
                output_dict = output.model_dump()
            else:
                msg = f"Invalid output type: {type(output)}"
                raise TypeError(msg)
            frontend_node["outputs"][index] = output_dict
        return frontend_node

    def update_outputs(self, frontend_node: dict, field_name: str, field_value: Any) -> dict:  # noqa: ARG002
        """Default implementation for updating outputs based on field changes.

        Subclasses can override this to modify outputs based on field_name and field_value.
        """
        return frontend_node

    def _set_output_types(self, outputs: list[Output]) -> None:
        for output in outputs:
            self._set_output_return_type(output)

    def _set_output_return_type(self, output: Output) -> None:
        if output.method is None:
            msg = f"Output {output.name} does not have a method"
            raise ValueError(msg)
        return_types = self._get_method_return_type(output.method)
        output.add_types(return_types)

    def _set_output_required_inputs(self) -> None:
        for output in self.outputs:
            if not output.method:
                continue
            method = getattr(self, output.method, None)
            if not method or not callable(method):
                continue
            try:
                source_code = inspect.getsource(method)
                ast_tree = ast.parse(dedent(source_code))
            except Exception:  # noqa: BLE001
                ast_tree = ast.parse(dedent(self._code or ""))

            visitor = RequiredInputsVisitor(self._inputs)
            visitor.visit(ast_tree)
            output.required_inputs = sorted(visitor.required_inputs)

    def get_output_by_method(self, method: Callable):
        # method is a callable and output.method is a string
        # we need to find the output that has the same method
        output = next((output for output in self._outputs_map.values() if output.method == method.__name__), None)
        if output is None:
            method_name = method.__name__ if hasattr(method, "__name__") else str(method)
            msg = f"Output with method {method_name} not found"
            raise ValueError(msg)
        return output

    def _inherits_from_component(self, method: Callable):
        # check if the method is a method from a class that inherits from Component
        # and that it is an output of that class
        return hasattr(method, "__self__") and isinstance(method.__self__, Component)

    def _method_is_valid_output(self, method: Callable):
        # check if the method is a method from a class that inherits from Component
        # and that it is an output of that class
        return (
            hasattr(method, "__self__")
            and isinstance(method.__self__, Component)
            and method.__self__.get_output_by_method(method)
        )

    def _build_error_string_from_matching_pairs(self, matching_pairs: list[tuple[Output, Input]]):
        text = ""
        for output, input_ in matching_pairs:
            text += f"{output.name}[{','.join(output.types)}]->{input_.name}[{','.join(input_.input_types or [])}]\n"
        return text

    def _find_matching_output_method(self, input_name: str, value: Component):
        """Find the output method from the given component and input name.

        Find the output method from the given component (`value`) that matches the specified input (`input_name`)
        in the current component.
        This method searches through all outputs of the provided component to find outputs whose types match
        the input types of the specified input in the current component. If exactly one matching output is found,
        it returns the corresponding method. If multiple matching outputs are found, it raises an error indicating
        ambiguity. If no matching outputs are found, it raises an error indicating that no suitable output was found.

        Args:
            input_name (str): The name of the input in the current component to match.
            value (Component): The component whose outputs are to be considered.

        Returns:
            Callable: The method corresponding to the matching output.

        Raises:
            ValueError: If multiple matching outputs are found, if no matching outputs are found,
                        or if the output method is invalid.
        """
        # Retrieve all outputs from the given component
        outputs = value._outputs_map.values()
        # Prepare to collect matching output-input pairs
        matching_pairs = []
        # Get the input object from the current component
        input_ = self._inputs[input_name]
        # Iterate over outputs to find matches based on types
        matching_pairs = [
            (output, input_)
            for output in outputs
            for output_type in output.types
            # Check if the output type matches the input's accepted types
            if input_.input_types and output_type in input_.input_types
        ]
        # If multiple matches are found, raise an error indicating ambiguity
        if len(matching_pairs) > 1:
            matching_pairs_str = self._build_error_string_from_matching_pairs(matching_pairs)
            msg = self.build_component_error_message(
                f"There are multiple outputs from {value.display_name} that can connect to inputs: {matching_pairs_str}"
            )
            raise ValueError(msg)
        # If no matches are found, raise an error indicating no suitable output
        if not matching_pairs:
            msg = self.build_input_error_message(input_name, f"No matching output from {value.display_name} found")
            raise ValueError(msg)
        # Get the matching output and input pair
        output, input_ = matching_pairs[0]
        # Ensure that the output method is a valid method name (string)
        if not isinstance(output.method, str):
            msg = self.build_component_error_message(
                f"Method {output.method} is not a valid output of {value.display_name}"
            )
            raise TypeError(msg)
        return getattr(value, output.method)

    def _process_connection_or_parameter(self, key, value) -> None:
        # Special handling for Loop components: check if we're setting a loop-enabled output
        if self._is_loop_connection(key, value):
            self._process_loop_connection(key, value)
            return

        input_ = self._get_or_create_input(key)
        # We need to check if callable AND if it is a method from a class that inherits from Component
        if isinstance(value, Component):
            # We need to find the Output that can connect to an input of the current component
            # if there's more than one output that matches, we need to raise an error
            # because we don't know which one to connect to
            value = self._find_matching_output_method(key, value)
        if callable(value) and self._inherits_from_component(value):
            try:
                self._method_is_valid_output(value)
            except ValueError as e:
                msg = f"Method {value.__name__} is not a valid output of {value.__self__.__class__.__name__}"
                raise ValueError(msg) from e
            self._connect_to_component(key, value, input_)
        else:
            self._set_parameter_or_attribute(key, value)

    def _is_loop_connection(self, key: str, value) -> bool:
        """Check if this is a loop feedback connection.

        A loop connection occurs when:
        1. The key matches an output name of this component
        2. That output has allows_loop=True
        3. The value is a callable method from another component
        """
        # Check if key matches a loop-enabled output
        if key not in self._outputs_map:
            return False

        output = self._outputs_map[key]
        if not getattr(output, "allows_loop", False):
            return False

        # Check if value is a callable method from a Component
        return callable(value) and self._inherits_from_component(value)

    def _process_loop_connection(self, key: str, value) -> None:
        """Process a loop feedback connection.

        Creates a special edge that connects the source component's output
        to this Loop component's loop-enabled output (not an input).
        """
        try:
            self._method_is_valid_output(value)
        except ValueError as e:
            msg = f"Method {value.__name__} is not a valid output of {value.__self__.__class__.__name__}"
            raise ValueError(msg) from e

        source_component = value.__self__
        self._components.append(source_component)
        source_output = source_component.get_output_by_method(value)
        target_output = self._outputs_map[key]

        # Create special loop feedback edge
        self._add_loop_edge(source_component, source_output, target_output)

    def _add_loop_edge(self, source_component, source_output, target_output) -> None:
        """Add a special loop feedback edge that targets an output instead of an input."""
        self._edges.append(
            {
                "source": source_component._id,
                "target": self._id,
                "data": {
                    "sourceHandle": {
                        "dataType": source_component.name or source_component.__class__.__name__,
                        "id": source_component._id,
                        "name": source_output.name,
                        "output_types": source_output.types,
                    },
                    "targetHandle": {
                        # Special loop edge structure - targets an output, not an input
                        "dataType": self.name or self.__class__.__name__,
                        "id": self._id,
                        "name": target_output.name,
                        "output_types": target_output.types,
                    },
                },
            }
        )

    def _process_connection_or_parameters(self, key, value) -> None:
        # if value is a list of components, we need to process each component
        # Note this update make sure it is not a list str | int | float | bool | type(None)
        if isinstance(value, list) and not any(
            isinstance(val, str | int | float | bool | type(None) | Message | Data | StructuredTool | dict)
            for val in value
        ):
            for val in value:
                self._process_connection_or_parameter(key, val)
        else:
            self._process_connection_or_parameter(key, value)

    def _get_or_create_input(self, key):
        try:
            return self._inputs[key]
        except KeyError:
            input_ = self._get_fallback_input(name=key, display_name=key)
            self._inputs[key] = input_
            # ``self.inputs`` resolves to the class attribute when the instance
            # has not shadowed it yet. Appending in that case mutates the
            # class-level list and leaks fallback values (e.g. a live LLM
            # client) into every future instance — which then crashes during
            # ``map_inputs`` deepcopy on the next ``Component()``. Promote to
            # an instance-local copy before mutating.
            if "inputs" not in self.__dict__:
                self.inputs = list(self.inputs) if self.inputs else []
            self.inputs.append(input_)
            return input_

    def _connect_to_component(self, key, value, input_) -> None:
        component = value.__self__
        self._components.append(component)
        output = component.get_output_by_method(value)
        self._add_edge(component, key, output, input_)

    def _add_edge(self, component, key, output, input_) -> None:
        self._edges.append(
            {
                "source": component._id,
                "target": self._id,
                "data": {
                    "sourceHandle": {
                        "dataType": component.name or component.__class__.__name__,
                        "id": component._id,
                        "name": output.name,
                        "output_types": output.types,
                    },
                    "targetHandle": {
                        "fieldName": key,
                        "id": self._id,
                        "inputTypes": input_.input_types,
                        "type": input_.field_type,
                    },
                },
            }
        )

    def _set_parameter_or_attribute(self, key, value) -> None:
        if isinstance(value, Component):
            methods = ", ".join([f"'{output.method}'" for output in value.outputs])
            msg = f"You set {value.display_name} as value for `{key}`. You should pass one of the following: {methods}"
            raise TypeError(msg)
        self.set_input_value(key, value)
        self._parameters[key] = value
        input_obj = self._inputs.get(key)
        if secret_text := _get_secret_text(input_obj, value):
            self._secret_values.add(secret_text)
        self._attributes[key] = _wrap_if_secret(input_obj, value)

    def __call__(self, **kwargs):
        self.set(**kwargs)

        return run_until_complete(self.run())

    async def _run(self):
        # Resolve callable inputs
        for key, _input in self._inputs.items():
            if asyncio.iscoroutinefunction(_input.value):
                self._inputs[key].value = await _input.value()
            elif callable(_input.value):
                self._inputs[key].value = await asyncio.to_thread(_input.value)

        self.set_attributes({})

        return await self.build_results()

    def __getattr__(self, name: str) -> Any:
        if "_attributes" in self.__dict__ and name in self.__dict__["_attributes"]:
            # It is a dict of attributes that are not inputs or outputs all the raw data it should have the loop input.
            return self.__dict__["_attributes"][name]
        if "_inputs" in self.__dict__ and name in self.__dict__["_inputs"]:
            return self.__dict__["_inputs"][name].value
        if "_outputs_map" in self.__dict__ and name in self.__dict__["_outputs_map"]:
            return self.__dict__["_outputs_map"][name]
        if name in BACKWARDS_COMPATIBLE_ATTRIBUTES:
            return self.__dict__[f"_{name}"]
        if name.startswith("_") and name[1:] in BACKWARDS_COMPATIBLE_ATTRIBUTES:
            return self.__dict__[name]
        if name == "graph":
            # If it got up to here it means it was going to raise
            session_id = self._session_id if hasattr(self, "_session_id") else None
            user_id = self._user_id if hasattr(self, "_user_id") else None
            flow_name = self._flow_name if hasattr(self, "_flow_name") else None
            flow_id = self._flow_id if hasattr(self, "_flow_id") else None
            run_id = self._run_id if hasattr(self, "_run_id") else None
            return PlaceholderGraph(
                flow_id=flow_id,
                user_id=str(user_id),
                session_id=session_id,
                run_id=run_id,
                context={},
                flow_name=flow_name,
            )
        msg = f"Attribute {name} not found in {self.__class__.__name__}"
        raise AttributeError(msg)

    def set_input_value(self, name: str, value: Any) -> None:
        if name in self._inputs:
            input_value = self._inputs[name].value
            if isinstance(input_value, Component):
                methods = ", ".join([f"'{output.method}'" for output in input_value.outputs])
                msg = self.build_input_error_message(
                    name,
                    f"You set {input_value.display_name} as value. You should pass one of the following: {methods}",
                )
                raise ValueError(msg)
            if callable(input_value) and hasattr(input_value, "__self__"):
                msg = self.build_input_error_message(
                    name, f"Input is connected to {input_value.__self__.display_name}.{input_value.__name__}"
                )
                raise ValueError(msg)
            try:
                self._inputs[name].value = value
            except Exception as e:
                msg = f"Error setting input value for {name}: {e}"
                raise ValueError(msg) from e
            if hasattr(self._inputs[name], "load_from_db"):
                self._inputs[name].load_from_db = False
        else:
            msg = self.build_component_error_message(f"Input {name} not found")
            raise ValueError(msg)

    def _validate_outputs(self) -> None:
        # Raise Error if some rule isn't met
        if self.selected_output is not None and self.selected_output not in self._outputs_map:
            output_names = ", ".join(list(self._outputs_map.keys()))
            msg = f"selected_output '{self.selected_output}' is not valid. Must be one of: {output_names}"
            raise ValueError(msg)

    def _map_parameters_on_frontend_node(self, frontend_node: ComponentFrontendNode) -> None:
        for name, value in self._parameters.items():
            frontend_node.set_field_value_in_template(name, value)
            input_obj = self._inputs.get(name)
            if input_obj is not None and hasattr(input_obj, "load_from_db"):
                frontend_node.set_field_load_from_db_in_template(name, bool(input_obj.load_from_db))

    def _map_parameters_on_template(self, template: dict) -> None:
        for name, value in self._parameters.items():
            try:
                template[name]["value"] = value
                input_obj = self._inputs.get(name)
                if input_obj is not None and "load_from_db" in template[name] and hasattr(input_obj, "load_from_db"):
                    template[name]["load_from_db"] = bool(input_obj.load_from_db)
            except KeyError as e:
                close_match = find_closest_match(name, list(template.keys()))
                if close_match:
                    msg = f"Parameter '{name}' not found in {self.__class__.__name__}. Did you mean '{close_match}'?"
                    raise ValueError(msg) from e
                msg = f"Parameter {name} not found in {self.__class__.__name__}. "
                raise ValueError(msg) from e

    def _get_method_return_type(self, method_name: str) -> list[str]:
        return_type = resolve_method_return_annotation(
            component_class=type(self),
            method_name=method_name,
            method_getter=lambda: getattr(self, method_name),
        )
        if return_type is None:
            return []
        extracted_return_types = self._extract_return_type(return_type)
        return [format_type(extracted_return_type) for extracted_return_type in extracted_return_types]

    def _update_template(self, frontend_node: dict):
        return frontend_node

    def to_frontend_node(self):
        # ! This part here is clunky but we need it like this for
        # ! backwards compatibility. We can change how prompt component
        # ! works and then update this later
        field_config = self.get_template_config(self)
        frontend_node = ComponentFrontendNode.from_inputs(**field_config)
        # for key in self._inputs:
        #     frontend_node.set_field_load_from_db_in_template(key, value=False)
        self._map_parameters_on_frontend_node(frontend_node)

        frontend_node_dict = frontend_node.to_dict(keep_name=False)
        frontend_node_dict = self._update_template(frontend_node_dict)
        self._map_parameters_on_template(frontend_node_dict["template"])

        frontend_node = ComponentFrontendNode.from_dict(frontend_node_dict)
        if not self._code:
            self.set_class_code()
        code_field = Input(
            dynamic=True,
            required=True,
            placeholder="",
            multiline=True,
            value=self._code,
            password=False,
            name="code",
            advanced=True,
            field_type="code",
            is_list=False,
        )
        frontend_node.template.add_field(code_field)

        for output in frontend_node.outputs:
            if output.types:
                continue
            return_types = self._get_method_return_type(output.method)
            output.add_types(return_types)

        frontend_node.validate_component()
        frontend_node.set_base_classes_from_outputs()

        # Get the node dictionary and add selected_output if specified
        node_dict = frontend_node.to_dict(keep_name=False)
        if self.selected_output is not None:
            node_dict["selected_output"] = self.selected_output

        return {
            "data": {
                "node": node_dict,
                "type": self.name or self.__class__.__name__,
                "id": self._id,
            },
            "id": self._id,
        }

    def _validate_inputs(self, params: dict) -> None:
        # Params keys are the `name` attribute of the Input objects
        """Validates and assigns input values from the provided parameters dictionary.

        For each parameter matching a defined input, sets the input's value and updates the parameter
        dictionary with the validated value.
        """
        for key, value in params.copy().items():
            if key not in self._inputs:
                continue
            input_ = self._inputs[key]
            # BaseInputMixin has a `validate_assignment=True`

            input_.value = value
            params[input_.name] = input_.value

    def set_attributes(self, params: dict) -> None:
        """Sets component attributes from the given parameters, preventing conflicts with reserved attribute names.

        Raises:
            ValueError: If a parameter name matches a reserved attribute not managed in _attributes and its
            value differs from the current attribute value.
        """
        self._validate_inputs(params)
        attributes = {}
        for key, value in params.items():
            if key in self.__dict__ and key not in self._attributes and value != getattr(self, key):
                msg = (
                    f"{self.__class__.__name__} defines an input parameter named '{key}' "
                    f"that is a reserved word and cannot be used."
                )
                raise ValueError(msg)
            input_obj = self._inputs.get(key)
            if secret_text := _get_secret_text(input_obj, value):
                self._secret_values.add(secret_text)
            attributes[key] = _wrap_if_secret(input_obj, value)
        for key, input_obj in self._inputs.items():
            if key not in attributes and key not in self._attributes:
                if secret_text := _get_secret_text(input_obj, input_obj.value):
                    self._secret_values.add(secret_text)
                attributes[key] = _wrap_if_secret(input_obj, _fallback_default(input_obj))

        self._attributes.update(attributes)

    def _set_outputs(self, outputs: list[dict]) -> None:
        self.outputs = [Output(**output) for output in outputs]
        for output in self.outputs:
            setattr(self, output.name, output)
            self._outputs_map[output.name] = output

    def register_secret_value(self, value: str) -> None:
        """Keep a runtime credential out of traces, logs, and outputs."""
        if value:
            self._secret_values.add(value)

    def _get_trace_value(self, input_: Any) -> Any:
        """Return an input value safe to send to tracing providers."""
        from lfx.inputs.input_mixin import FieldTypes

        # Auth, connection and MCP values can hold credentials without password=True.
        credential_types = {FieldTypes.AUTH, FieldTypes.CONNECTION, FieldTypes.MCP}
        if getattr(input_, "password", False) or getattr(input_, "field_type", None) in credential_types:
            return "**********"
        value = input_.value
        # Header inputs are plain dicts or tables, so mask credential headers by name.
        if "header" in input_.name.lower():
            value = _mask_credential_headers(value)
        return self._sanitize_trace_value(value)

    def get_trace_as_inputs(self):
        predefined_inputs = {
            input_.name: self._get_trace_value(input_)
            for input_ in self.inputs
            if hasattr(input_, "trace_as_input") and input_.trace_as_input
        }
        # Runtime inputs
        runtime_inputs = {
            name: self._get_trace_value(input_) for name, input_ in self._inputs.items() if hasattr(input_, "value")
        }
        return {**predefined_inputs, **runtime_inputs}

    def get_trace_as_metadata(self):
        return {
            input_.name: self._get_trace_value(input_)
            for input_ in self.inputs
            if hasattr(input_, "trace_as_metadata") and input_.trace_as_metadata
        }

    async def _build_with_tracing(self):
        inputs = self.get_trace_as_inputs()
        metadata = self.get_trace_as_metadata()
        async with self.tracing_service.trace_component(self, self.trace_name, inputs, metadata):
            results, artifacts = await self._build_results()
            self.tracing_service.set_outputs(self.trace_name, self._sanitize_trace_value(results))

        return results, artifacts

    async def _build_without_tracing(self):
        return await self._build_results()

    def _model_provider_policy_id(self) -> str | None:
        """Return the stable policy identity for a standalone model component."""
        # Enforce provider policy before tracing, input setup, output methods,
        # credential lookup, or provider imports. This closes the legacy saved
        # standalone-node path that does not use unified_models.get_llm().
        from lfx.base.embeddings.model import LCEmbeddingsModel
        from lfx.base.models.model import LCModelComponent

        if not isinstance(self, LCModelComponent | LCEmbeddingsModel):
            explicit_id = getattr(self, "model_provider_id", None)
            if not isinstance(explicit_id, str) or not explicit_id.strip():
                return None
            if not any(output.method in {"build_model", "build_embeddings"} for output in self.outputs):
                return None

        from lfx.base.models.provider_registry import (
            model_component_provider_id,
            uses_standalone_model_provider_policy,
        )

        if not uses_standalone_model_provider_policy(self):
            return None
        return model_component_provider_id(self)

    def _selected_model_provider_policy_ids(self, parameters: Mapping[str, Any] | None = None) -> tuple[str, ...]:
        """Return providers from every raw ModelInput selection before input hydration."""
        from lfx.base.models.provider_registry import model_component_policy_mode, resolve_provider_id
        from lfx.inputs.inputs import ModelInput

        if model_component_policy_mode(self) == "none":
            return ()
        effective_parameters = parameters if parameters is not None else getattr(self, "_parameters", None)
        if not isinstance(effective_parameters, Mapping):
            return ()

        from lfx.base.models.provider_selection import raw_model_provider_names

        names = (
            input_.name
            for input_ in getattr(self, "_inputs", {}).values()
            if isinstance(input_, ModelInput) and isinstance(input_.name, str)
        )
        return tuple(
            dict.fromkeys(resolve_provider_id(name) for name in raw_model_provider_names(names, effective_parameters))
        )

    def _selected_model_provider_policy_id(self, parameters: Mapping[str, Any] | None = None) -> str | None:
        """Return the first selected ModelInput provider for compatibility."""
        return next(iter(self._selected_model_provider_policy_ids(parameters)), None)

    def _standalone_model_policy_selection(
        self, parameters: Mapping[str, Any] | None = None
    ) -> tuple[tuple[str, ...], str | None]:
        """Read a standalone model's public identity without hydrating its inputs."""
        from lfx.base.embeddings.model import LCEmbeddingsModel

        methods = {output.method for output in self.outputs}
        # Historical embedding nodes also inherit LCModelComponent. Their
        # declared builder, rather than their base class alone, identifies the
        # model type. Mixed outputs check both typed identities.
        model_type: str | None = (
            "embeddings" if isinstance(self, LCEmbeddingsModel) or "build_embeddings" in methods else "llm"
        )
        if {"build_model", "build_embeddings"}.issubset(methods):
            model_type = None

        model_names: list[str] = []

        def read_input(name):
            return parameters[name] if parameters is not None and name in parameters else getattr(self, name, None)

        for name in ("model_name", "model", "model_id"):
            input_ = self._inputs.get(name)
            if input_ is None:
                continue
            # Explicit vertex parameters win over the component's saved default.
            # An unresolved upstream value is checked again by the builder after
            # hydration; it must never be reinterpreted as a default model.
            value = read_input(name)
            if isinstance(value, str) and value:
                model_names.append(value)
                if name == "model_id" and value == "custom" and "custom_model" in self._inputs:
                    custom_model = read_input("custom_model")
                    if isinstance(custom_model, str) and custom_model:
                        model_names.append(custom_model)

        # SDK kwargs can override the serialized request model even when the
        # visible selector is allowed (OpenAI's extra_body is merged last).
        # Check every configured identity rather than replacing the selector.
        kwargs = read_input("model_kwargs") if "model_kwargs" in self._inputs else None
        if isinstance(kwargs, Mapping):
            extra_body = kwargs.get("extra_body")
            for overrides in (kwargs, extra_body):
                if not isinstance(overrides, Mapping):
                    continue
                for name in ("model", "model_name", "model_id"):
                    value = overrides.get(name)
                    if isinstance(value, str) and value and value not in model_names:
                        model_names.append(value)
        return tuple(model_names), model_type

    async def _additional_model_provider_policy_ids(
        self,
        purpose: ModelProviderPolicyPurpose,
        parameters: Mapping[str, Any] | None = None,
    ) -> tuple[str, ...]:
        """Resolve provider identities not represented by top-level ModelInputs.

        Components with legacy provider selectors or provider metadata stored
        behind another resource can override this hook. It runs before input
        hydration, so implementations must only inspect raw parameters or
        non-secret metadata.
        """
        _ = purpose, parameters
        return ()

    def require_model_provider_policy(self, purpose: ModelProviderPolicyPurpose) -> None:
        """Gate standalone model/embedding components before sensitive work."""
        provider_id = self._model_provider_policy_id()
        if provider_id is None:
            return

        from lfx.services.model_provider_policy import require_model_provider

        snapshot = require_model_provider(
            user_id=self.user_id,
            provider=provider_id,
            purpose=purpose,
        )
        model_names, model_type = self._standalone_model_policy_selection()
        for model_name in model_names:
            snapshot.require_model(provider_id, model_name, model_type=model_type)

    async def arequire_model_provider_policy(
        self,
        purpose: ModelProviderPolicyPurpose,
        *,
        user_id: UUID | str | None = None,
        parameters: Mapping[str, Any] | None = None,
    ) -> None:
        """Gate runtime use through the hierarchy-refreshing async policy hook."""
        provider_ids = list(self._selected_model_provider_policy_ids(parameters))
        for provider_id in await self._additional_model_provider_policy_ids(purpose, parameters):
            if provider_id not in provider_ids:
                provider_ids.append(provider_id)
        if (standalone_provider_id := self._model_provider_policy_id()) and standalone_provider_id not in provider_ids:
            provider_ids.insert(0, standalone_provider_id)
        if not provider_ids:
            return

        from lfx.services.model_provider_policy import aresolve_model_provider_policy

        snapshot = await aresolve_model_provider_policy(
            user_id=self.user_id if user_id is None else user_id,
            providers=provider_ids,
            purpose=purpose,
        )
        for provider_id in provider_ids:
            snapshot.require(provider_id)
        if standalone_provider_id:
            model_names, model_type = self._standalone_model_policy_selection(parameters)
            for model_name in model_names:
                snapshot.require_model(standalone_provider_id, model_name, model_type=model_type)

    def _integration_policy_inputs(self):
        """Return every connection-reference input this component declares."""
        from lfx.inputs.inputs import ConnectionRefInput

        return [input_model for input_model in self._inputs.values() if isinstance(input_model, ConnectionRefInput)]

    def select_integration_capabilities(self, capability_ids: tuple[str, ...]) -> tuple[str, ...]:
        """Select the declared capabilities this invocation will execute.

        Action-picker bundles override this pure hook using their current input
        values. Return a non-empty subset of the supplied capability IDs, never
        policy keys. The default requires every declared capability. This hook
        runs before the output method, and again before credential resolution;
        it must not perform I/O or mutate the component's inputs.
        """
        return capability_ids

    def _selected_integration_capabilities(self, provider_id: str, capability_ids: Iterable[str]) -> tuple[str, ...]:
        """Validate bundle selection before it can narrow an execution gate."""
        from lfx.integrations.errors import ActionUnsupportedError

        declared = tuple(capability_ids)
        if not declared:
            return ()
        if type(self)._get_tools is not Component._get_tools or type(self).to_toolkit is not Component.to_toolkit:
            # A custom toolset can return arbitrary callables, independently of
            # the picker's current value. Its leases and construction must cover
            # every action until it supplies a per-tool capability contract.
            return declared
        selected = tuple(self.select_integration_capabilities(declared))
        if not selected or not set(selected).issubset(declared):
            raise ActionUnsupportedError(provider=provider_id, http_status=422)
        return selected

    def _require_integration_policy_for_input(self, input_model, purpose=None) -> tuple[str, ...]:
        """Gate a connection's selected actions and return their capability IDs."""
        from lfx.services.integration_policy import (
            IntegrationPolicyPurpose,
            require_integration_actions,
        )

        effective_purpose = purpose or IntegrationPolicyPurpose.USE
        capability_ids = self._selected_integration_capabilities(input_model.provider, input_model.capabilities)
        self._require_headless_integration_support(input_model.provider, capability_ids)
        require_integration_actions(
            user_id=self.user_id,
            provider_id=input_model.provider,
            policy_keys=(),
            capability_ids=capability_ids,
            purpose=effective_purpose,
        )
        return capability_ids

    def _require_headless_integration_support(self, provider_id: str, capability_ids: Iterable[str]) -> None:
        from lfx.services.integration_policy.utils import require_headless_integration_support

        graph = getattr(self, "graph", None)
        principal = getattr(graph, "execution_principal", None)
        if principal is not None and principal.kind == "headless_operator":
            require_headless_integration_support(provider_id, capability_ids)

    def require_integration_policy(self, purpose=None) -> None:
        """Gate the selected integration actions before any adapter can run.

        A blocked action must fail before the component body executes, not only
        when a credential is resolved. Two declarations are checked, for the
        same reason discovery reads both: a connection-backed component names
        its actions on its ``ConnectionRefInput``, while an API-key-mode action
        component names none and is identified by the bundle capability whose
        ``component_ref`` is this class.
        """
        from lfx.services.integration_policy import (
            IntegrationPolicyPurpose,
            require_integration_actions,
        )
        from lfx.services.integration_policy.utils import integration_capabilities_for_component_class

        effective_purpose = purpose or IntegrationPolicyPurpose.USE
        for input_model in self._integration_policy_inputs():
            self._require_integration_policy_for_input(input_model, effective_purpose)

        for provider_id, capabilities in integration_capabilities_for_component_class(type(self).__name__).items():
            selected = self._selected_integration_capabilities(provider_id, capabilities)
            self._require_headless_integration_support(provider_id, selected)
            require_integration_actions(
                user_id=self.user_id,
                provider_id=provider_id,
                policy_keys=(),
                capability_ids=selected,
                purpose=effective_purpose,
            )

    def _require_integration_providers_for_toolkit(self) -> None:
        """Gate tool construction before invocation arguments are available."""
        from lfx.services.integration_policy import require_integration_provider
        from lfx.services.integration_policy.utils import integration_capabilities_for_component_class

        providers = {input_model.provider for input_model in self._integration_policy_inputs()}
        providers.update(integration_capabilities_for_component_class(type(self).__name__))
        for provider_id in providers:
            require_integration_provider(user_id=self.user_id, provider_id=provider_id)

    async def build_results(self):
        """Build the results of the component."""
        from lfx.services.integration_policy import IntegrationPolicyPurpose
        from lfx.services.model_provider_policy import ModelProviderPolicyPurpose

        running_output = self.__dict__.get("_running_output")
        if running_output is not None:
            # Raised before the error-reporting block so the outer build reports it exactly once.
            msg = (
                f'Output "{running_output.name}" of "{self.display_name}" uses method "{running_output.method}", '
                f'which runs the component again instead of returning a value. Define "{running_output.method}" '
                "on the component."
            )
            raise RuntimeError(msg)

        self.require_model_provider_policy(ModelProviderPolicyPurpose.USE)

        if hasattr(self, "graph"):
            session_id = self.graph.session_id
        elif hasattr(self, "_session_id"):
            session_id = self._session_id
        else:
            session_id = None
        try:
            outputs = self._get_outputs_to_process()
            if (
                outputs
                and all(output.method == "to_toolkit" for output in outputs)
                and type(self)._get_tools is Component._get_tools
                and type(self).to_toolkit is Component.to_toolkit
            ):
                # A tool's action can be an argument supplied later by the
                # agent. Its invocation wrapper gates that selection after set().
                self._require_integration_providers_for_toolkit()
            else:
                self.require_integration_policy(IntegrationPolicyPurpose.USE)
            if self.tracing_service:
                return await self._build_with_tracing()
            return await self._build_without_tracing()
        except StreamingError as e:
            await self.send_error(
                exception=e.cause,
                session_id=session_id,
                trace_name=getattr(self, "trace_name", None),
                source=e.source,
            )
            raise e.cause  # noqa: B904
        except Exception as e:
            await self.send_error(
                exception=e,
                session_id=session_id,
                source=Source(id=self._id, display_name=self.display_name, source=self.display_name),
                trace_name=getattr(self, "trace_name", None),
            )
            raise

    async def _build_results(self) -> tuple[dict, dict]:
        results, artifacts = {}, {}

        self._ensure_code_execution_policy()
        self._pre_run_setup_if_needed()
        self._handle_tool_mode()

        for output in self._get_outputs_to_process():
            self._current_output = output.name
            result = await self._get_output_result(output)
            # Output.value is the private graph-edge cache; results are display-facing copies.
            results[output.name] = self._sanitize_secret_values(result)
            artifacts[output.name] = self._build_artifact(result)
            self._log_output(output)

        self._finalize_results(results, artifacts)
        return results, artifacts

    def _ensure_code_execution_policy(self) -> None:
        """Enforce server policy before a registered code-execution component runs."""
        # Keep these imports local because Component is foundational and flow validation
        # imports component-loading helpers that eventually depend on this module.
        from lfx.utils.flow_validation import is_code_execution_component
        from lfx.utils.python_repl_security import ensure_code_execution_enabled

        if is_code_execution_component(type(self).__name__, self.name, self.display_name):
            ensure_code_execution_enabled()

    def _pre_run_setup_if_needed(self):
        if hasattr(self, "_pre_run_setup"):
            self._pre_run_setup()

    def _handle_tool_mode(self):
        if (
            hasattr(self, "outputs") and any(getattr(_input, "tool_mode", False) for _input in self.inputs)
        ) or self.add_tool_output:
            self._append_tool_to_outputs_map()

    def _should_process_output(self, output):
        """Determines whether a given output should be processed based on vertex edge configuration.

        Returns True if the component has no vertex or outgoing edges, or if the output's name is among
        the vertex's source edge names.
        """
        if not self._vertex or not self._vertex.outgoing_edges:
            return True
        return output.name in self._vertex.edges_source_names

    def _get_outputs_to_process(self):
        """Returns a list of outputs to process, ordered according to self.outputs.

        Outputs are included only if they should be processed, as determined by _should_process_output.
        First processes outputs in the order defined by self.outputs, then processes any remaining outputs
        from _outputs_map that weren't in self.outputs.

        Returns:
            list: Outputs to be processed in the defined order.

        Raises:
            ValueError: If an output name in self.outputs is not present in _outputs_map.
        """
        result = []
        processed_names = set()

        # First process outputs in the order defined by self.outputs
        for output in self.outputs:
            output_obj = self._outputs_map.get(output.name, deepcopy(output))
            if self._should_process_output(output_obj):
                result.append(output_obj)
                processed_names.add(output_obj.name)

        # Then process any remaining outputs from _outputs_map
        for name, output_obj in self._outputs_map.items():
            if name not in processed_names and self._should_process_output(output_obj):
                result.append(output_obj)

        return result

    async def _get_output_result(self, output):
        """Computes and returns the result for a given output, applying caching and output options.

        If the output is cached and a value is already defined, returns the cached value. Otherwise,
        invokes the associated output method asynchronously, applies output options, updates the cache,
        and returns the result. Raises a ValueError if the output method is not defined, or a TypeError
        if the method invocation fails.
        """
        if output.cache and output.value != UNDEFINED:
            return output.value

        if output.method is None:
            msg = f'Output "{output.name}" does not have a method defined.'
            raise ValueError(msg)

        try:
            method = getattr(self, output.method)
        except AttributeError as e:
            if hasattr(type(self), output.method):
                raise
            msg = (
                f'Output "{output.name}" of "{self.display_name}" uses method "{output.method}", '
                "which the component does not define."
            )
            raise AttributeError(msg) from e
        # A sync output method that merely wraps a coroutine (``delegates_to``) is awaited
        # directly instead of running in a thread that would spin up its own event loop.
        async_method = async_delegate_target(self, output.method)
        previous_running_output = self.__dict__.get("_running_output")
        self._running_output = output
        try:
            if async_method is not None:
                result = await async_method()
            elif inspect.iscoroutinefunction(method):
                result = await method()
            else:
                result = await asyncio.to_thread(method)
        except TypeError as e:
            msg = f'Error running method "{output.method}": {e}'
            raise TypeError(msg) from e
        finally:
            self._running_output = previous_running_output

        if (
            self._vertex is not None
            and isinstance(result, Message)
            and result.flow_id is None
            and self._vertex.graph.flow_id is not None
        ):
            result.set_flow_id(self._vertex.graph.flow_id)
        result = output.apply_options(result)
        # Keep the edge value usable. Human-facing copies are sanitized in _build_results.
        output.value = result

        return result

    async def resolve_output(self, output_name: str) -> Any:
        """Resolves and returns the value for a specified output by name.

        If output caching is enabled and a value is already available, returns the cached value;
        otherwise, computes and returns the output result. Raises a KeyError if the output name
        does not exist.
        """
        output = self._outputs_map.get(output_name)
        if output is None:
            msg = (
                f"Sorry, an output named '{output_name}' could not be found. "
                "Please ensure that the output is correctly configured and try again."
            )
            raise KeyError(msg)
        if output.cache and output.value != UNDEFINED:
            return output.value
        return await self._get_output_result(output)

    def _build_artifact(self, result):
        """Builds an artifact dictionary containing a string representation, raw data, and type for a result.

        The artifact includes a human-readable representation, the processed raw result, and its determined type.
        """
        custom_repr = self.custom_repr()
        if custom_repr is None and isinstance(result, dict | Data | str):
            custom_repr = result
        custom_repr = self._sanitize_secret_values(custom_repr)
        if not isinstance(custom_repr, str):
            custom_repr = str(custom_repr)

        raw = self._process_raw_result(result)
        raw = self._sanitize_secret_values(raw)
        artifact_type = get_artifact_type(self.status or raw, result)
        raw, artifact_type = post_process_raw(raw, artifact_type)
        return {"repr": custom_repr, "raw": raw, "type": artifact_type}

    def _sanitize_secret_string(self, value: str, secret_values: set[str] | None = None) -> str:
        secret_values = self._secret_values if secret_values is None else secret_values
        for secret in sorted(secret_values, key=len, reverse=True):
            value = value.replace(secret, "**********")
        return value

    def _sanitize_secret_values(self, value, secret_values: set[str] | None = None):
        """Return a sanitized value without mutating caller-owned Message or Data objects.

        Password input values are masked unless ``secret_values`` names the strings to mask.
        """
        secret_values = self._secret_values if secret_values is None else secret_values
        if not secret_values:
            return _mask_secret_value(value)
        value = _mask_secret_value(value)
        if isinstance(value, str):
            return self._sanitize_secret_string(value, secret_values)
        if isinstance(value, Message):
            sanitized = value.model_copy(
                update={
                    "data": self._sanitize_secret_values(value.data, secret_values),
                    "content_blocks": list(value.content_blocks),
                }
            )
            if isinstance(value.text, str):
                sanitized.text = self._sanitize_secret_string(value.text, secret_values)
            return sanitized
        if isinstance(value, Data):
            default_value = value.default_value
            if isinstance(default_value, str):
                default_value = self._sanitize_secret_string(default_value, secret_values)
            return value.model_copy(
                update={"data": self._sanitize_secret_values(value.data, secret_values), "default_value": default_value}
            )
        if isinstance(value, dict):
            return {key: self._sanitize_secret_values(item, secret_values) for key, item in value.items()}
        if isinstance(value, list):
            return [self._sanitize_secret_values(item, secret_values) for item in value]
        if isinstance(value, tuple):
            return tuple(self._sanitize_secret_values(item, secret_values) for item in value)
        return value

    def _sanitize_trace_value(self, value):
        """Return a copy for tracing providers, masking password values and credential header and MCP env values."""
        trace_secret_values = {text for input_ in self._inputs.values() for text in _get_trace_secret_texts(input_)}
        return self._sanitize_secret_values(value, self._secret_values | trace_secret_values)

    def _process_raw_result(self, result):
        return self.extract_data(result)

    def extract_data(self, result):
        """Extract the data from the result. this is where the self.status is set."""
        if isinstance(result, Message):
            self.status = result.get_text()
            return (
                self.status if self.status is not None else "No text available"
            )  # Provide a default message if .text_key is missing
        # IMPORTANT: keep this before the generic `hasattr(result, "data")` branch.
        # pandas objects expose a `.data` attribute, but for DataFrame/Series we must
        # preserve the object rather than returning its underlying array/manager.
        if isinstance(result, pd.DataFrame | pd.Series):
            return result
        if hasattr(result, "data"):
            return result.data
        if hasattr(result, "model_dump"):
            return result.model_dump()
        if isinstance(result, Data | dict | str):
            return result.data if isinstance(result, Data) else result

        if self.status:
            return self.status
        return result

    def _log_output(self, output):
        self._output_logs[output.name] = self._logs
        self._logs = []
        self._current_output = ""

    def _finalize_results(self, results, artifacts):
        self.status = self._sanitize_secret_values(self.status)
        self.repr_value = self._sanitize_secret_values(self.repr_value)
        self._artifacts = artifacts
        self._results = results
        if self.tracing_service:
            self.tracing_service.set_outputs(self.trace_name, self._sanitize_trace_value(results))

    def custom_repr(self):
        repr_value = self.status if self.repr_value == "" else self.repr_value
        if isinstance(repr_value, dict):
            return yaml.dump(repr_value)
        if isinstance(repr_value, str):
            return repr_value
        if isinstance(repr_value, BaseModel) and not isinstance(repr_value, Data):
            return str(repr_value)
        return repr_value

    def build_inputs(self):
        """Builds the inputs for the custom component.

        Returns:
            List[Input]: The list of inputs.
        """
        # This function is similar to build_config, but it will process the inputs
        # and return them as a dict with keys being the Input.name and values being the Input.model_dump()
        self.inputs = self.template_config.get("inputs", [])
        if not self.inputs:
            return {}
        return {_input.name: _input.model_dump(by_alias=True, exclude_none=True) for _input in self.inputs}

    def _get_field_order(self):
        try:
            inputs = self.template_config["inputs"]
            return [field.name for field in inputs]
        except KeyError:
            return []

    def build(self, **kwargs) -> None:
        self.set_attributes(kwargs)

    def _get_fallback_input(self, **kwargs):
        return Input(**kwargs)

    async def to_toolkit(self) -> list[Tool]:
        """Convert component to a list of tools.

        This is a template method that defines the skeleton of the toolkit creation
        algorithm. Subclasses can override _get_tools() to provide custom tool
        implementations while maintaining the metadata update functionality.

        Returns:
            list[Tool]: A list of tools with updated metadata. Each tool contains:
                - name: The name of the tool
                - description: A description of what the tool does
                - tags: List of tags associated with the tool
        """
        # Get tools from subclass implementation
        # Handle both sync and async _get_tools methods
        if type(self)._get_tools is not Component._get_tools:
            self.require_integration_policy()
        if asyncio.iscoroutinefunction(self._get_tools):
            tools = await self._get_tools()
        else:
            tools = self._get_tools()

        if hasattr(self, TOOLS_METADATA_INPUT_NAME):
            tools = self._filter_tools_by_status(tools=tools, metadata=self.tools_metadata)
            return self._update_tools_with_metadata(tools=tools, metadata=self.tools_metadata)

        # If no metadata exists yet, filter based on enabled_tools
        component_toolkit: type[ComponentToolkit] = get_component_toolkit()
        return component_toolkit(component=self).protect_tools(self._filter_tools_by_status(tools=tools, metadata=None))

    async def _get_tools(self) -> list[Tool]:
        """Get the list of tools for this component.

        This method can be overridden by subclasses to provide custom tool implementations.
        The default implementation uses ComponentToolkit.

        Returns:
            list[Tool]: List of tools provided by this component
        """
        component_toolkit: type[ComponentToolkit] = get_component_toolkit()
        return component_toolkit(component=self).get_tools(callbacks=self.get_langchain_callbacks())

    def _extract_tools_tags(self, tools_metadata: list[dict]) -> list[str]:
        """Extract the first tag from each tool's metadata."""
        return [tool["tags"][0] for tool in tools_metadata if tool["tags"]]

    def _update_tools_with_metadata(self, tools: list[Tool], metadata: DataFrame | None) -> list[Tool]:
        """Update tools with provided metadata."""
        component_toolkit: type[ComponentToolkit] = get_component_toolkit()
        return component_toolkit(component=self, metadata=metadata).update_tools_metadata(tools=tools)

    def check_for_tool_tag_change(self, old_tags: list[str], new_tags: list[str]) -> bool:
        # First check length - if different lengths, they can't be equal
        if len(old_tags) != len(new_tags):
            return True
        # Use set comparison for O(n) average case complexity, earlier the old_tags.sort() != new_tags.sort() was used
        return set(old_tags) != set(new_tags)

    def _filter_tools_by_status(self, tools: list[Tool], metadata: pd.DataFrame | None) -> list[Tool]:
        """Filter tools based on their status in metadata.

        Args:
            tools (list[Tool]): List of tools to filter.
            metadata (list[dict] | None): Tools metadata containing status information.

        Returns:
            list[Tool]: Filtered list of tools.
        """
        # Convert metadata to a list of dicts if it's a DataFrame
        metadata_dict = None  # Initialize as None to avoid lint issues with empty dict
        if isinstance(metadata, pd.DataFrame):
            metadata_dict = metadata.to_dict(orient="records")

        # If metadata is None or empty, use enabled_tools
        if not metadata_dict:
            enabled = self.enabled_tools
            return (
                tools
                if enabled is None
                else [
                    tool for tool in tools if any(enabled_name in [tool.name, *tool.tags] for enabled_name in enabled)
                ]
            )

        # Ensure metadata is a list of dicts
        if not isinstance(metadata_dict, list):
            return tools

        # Create a mapping of tool names to their status
        tool_status = {item["name"]: item.get("status", True) for item in metadata_dict}
        return [tool for tool in tools if tool_status.get(tool.name, True)]

    def _build_tool_data(self, tool: Tool) -> dict:
        if tool.metadata is None:
            tool.metadata = {}
        return {
            "name": tool.name,
            "description": tool.description,
            "tags": tool.tags if hasattr(tool, "tags") and tool.tags else [tool.name],
            "status": True,  # Initialize all tools with status True
            "approval_actions": tool.metadata.get("approval_actions") or [],  # HITL decisions per action (LE-1447)
            "display_name": tool.metadata.get("display_name", tool.name),
            "display_description": tool.metadata.get("display_description", tool.description),
            "readonly": tool.metadata.get("readonly", False),
            "args": tool.args,
            # "args_schema": tool.args_schema,
        }

    async def _build_tools_metadata_input(self):
        try:
            from lfx.inputs.inputs import ToolsInput
        except ImportError as e:
            msg = "Failed to import ToolsInput from lfx.inputs.inputs"
            raise ImportError(msg) from e
        placeholder = None
        tools = []
        try:
            # Handle both sync and async _get_tools methods
            # TODO: this check can be remomved ince get tools is async
            if asyncio.iscoroutinefunction(self._get_tools):
                tools = await self._get_tools()
            else:
                tools = self._get_tools()

            placeholder = "Loading actions..." if len(tools) == 0 else ""
        except (TimeoutError, asyncio.TimeoutError):
            placeholder = "Timeout loading actions"
        except (ConnectionError, OSError, ValueError):
            placeholder = "Error loading actions"
        # Always use the latest tool data
        tool_data = [self._build_tool_data(tool) for tool in tools]
        # print(tool_data)
        if hasattr(self, TOOLS_METADATA_INPUT_NAME):
            old_tags = self._extract_tools_tags(self.tools_metadata)
            new_tags = self._extract_tools_tags(tool_data)
            if self.check_for_tool_tag_change(old_tags, new_tags):
                # If enabled tools are set, update status based on them
                enabled = self.enabled_tools
                if enabled is not None:
                    for item in tool_data:
                        item["status"] = any(enabled_name in [item["name"], *item["tags"]] for enabled_name in enabled)
                self.tools_metadata = tool_data
            else:
                # Merge: preserve user-editable fields from old metadata,
                # update code-derived fields (args) from new tool data.
                # For description: only preserve if the user actually edited it
                # (detected by comparing description to display_description).
                old_by_tag = {}
                for item in self.tools_metadata:
                    tags = item.get("tags", [])
                    if tags:
                        old_by_tag[tags[0]] = item
                for item in tool_data:
                    tags = item.get("tags", [])
                    old = old_by_tag.get(tags[0]) if tags else None
                    if old:
                        item["status"] = old.get("status", True)
                        item["approval_actions"] = old.get("approval_actions") or []
                        item["name"] = old.get("name", item["name"])
                        # Preserve description only if user customized it
                        old_desc = old.get("description", "")
                        old_display = old.get("display_description", "")
                        if old_desc and old_desc != old_display:
                            item["description"] = old_desc
                self.tools_metadata = tool_data
        else:
            # If enabled tools are set, update status based on them
            enabled = self.enabled_tools
            if enabled is not None:
                for item in tool_data:
                    item["status"] = any(enabled_name in [item["name"], *item["tags"]] for enabled_name in enabled)
            self.tools_metadata = tool_data

        return ToolsInput(
            name=TOOLS_METADATA_INPUT_NAME,
            placeholder=placeholder,
            display_name="Actions",
            info=TOOLS_METADATA_INFO,
            value=tool_data,
        )

    def get_project_name(self):
        if hasattr(self, "_tracing_service") and self.tracing_service:
            return self.tracing_service.project_name
        return "Langflow"

    def log(self, message: LoggableType | list[LoggableType], name: str | None = None) -> None:
        """Logs a message.

        Args:
            message (LoggableType | list[LoggableType]): The message to log.
            name (str, optional): The name of the log. Defaults to None.
        """
        if name is None:
            name = f"Log {len(self._logs) + 1}"
        message = self._sanitize_secret_values(message)
        log = Log(message=message, type=get_artifact_type(message), name=name)
        self._logs.append(log)
        if self.tracing_service and self._vertex:
            try:
                trace_log = log.model_copy(update={"message": self._sanitize_trace_value(log.message)})
                self.tracing_service.add_log(trace_name=self.trace_name, log=trace_log)
            except RuntimeError as e:
                # No component context available (e.g., when called as a tool outside normal execution)
                # Logs are still stored in self._logs for later retrieval
                from lfx.log.logger import logger

                logger.warning(
                    f"Component '{self.display_name}' logging outside execution context: {e}. "
                    "Log stored locally but not sent to tracing service."
                )
        if self._event_manager is not None and self._current_output:
            data = log.model_dump()
            data["output"] = self._current_output
            data["component_id"] = self._id
            self._event_manager.on_log(data=data)

    def _append_tool_output(self) -> None:
        if next((output for output in self.outputs if output.name == TOOL_OUTPUT_NAME), None) is None:
            self.outputs.append(
                Output(
                    name=TOOL_OUTPUT_NAME,
                    display_name=TOOL_OUTPUT_DISPLAY_NAME,
                    method="to_toolkit",
                    types=["Tool"],
                )
            )

    def is_connected_to_chat_output(self) -> bool:
        # Lazy import to avoid circular dependency
        from lfx.graph.utils import has_chat_output

        return has_chat_output(self.graph.get_vertex_neighbors(self._vertex))

    def is_connected_to_chat_input(self) -> bool:
        # Lazy import to avoid circular dependency
        from lfx.graph.utils import has_chat_input

        if self.graph is None:
            return False
        return has_chat_input(self.graph.get_vertex_neighbors(self._vertex))

    def _should_skip_message(self, message: Message) -> bool:
        """Check if the message should be skipped based on vertex configuration and message type.

        When a message is skipped:
        - It is NOT stored in the database
        - It will NOT have an ID (message.get_id() will return None)
        - It is still returned to the caller, but no events are sent to the frontend

        Messages are skipped when:
        - The component is not an input or output vertex
        - The component is not connected to a Chat Output
        - The component does not have _stream_to_playground=True (set by parent for inner graphs)
        - The message is not an ErrorMessage

        This prevents intermediate components from cluttering the database with messages
        that aren't meant to be displayed in the chat UI.

        Returns:
            bool: True if the message should be skipped, False otherwise
        """
        # If parent explicitly enabled streaming for this inner graph component
        if getattr(self, "_stream_to_playground", False):
            return False

        return (
            self._vertex is not None
            and not (self._vertex.is_output or self._vertex.is_input)
            and not self.is_connected_to_chat_output()
            and not isinstance(message, ErrorMessage)
        )

    def _ensure_message_required_fields(self, message: Message) -> None:
        """Ensure message has required fields for storage (session_id, sender, sender_name).

        Only sets default values if the fields are not already provided.
        """
        from lfx.utils.constants import MESSAGE_SENDER_AI, MESSAGE_SENDER_NAME_AI

        # Set default session_id from graph if not already set
        if (
            not message.session_id
            and hasattr(self, "graph")
            and hasattr(self.graph, "session_id")
            and self.graph.session_id
        ):
            session_id = (
                UUID(self.graph.session_id) if isinstance(self.graph.session_id, str) else self.graph.session_id
            )
            message.session_id = session_id

        # Set default sender if not set (preserves existing values)
        if not message.sender:
            message.sender = MESSAGE_SENDER_AI

        # Set default sender_name if not set (preserves existing values)
        if not message.sender_name:
            message.sender_name = MESSAGE_SENDER_NAME_AI

    async def send_message(self, message: Message, id_: str | None = None, *, skip_db_update: bool = False):
        """Send a message with optional database update control.

        This is the central method for sending messages in Langflow. It handles:
        - Message storage in the database (unless skipped)
        - Event emission to the frontend
        - Streaming support
        - Error handling and cleanup

        Message ID Rules:
        - Persisted messages get an ID from storage; ephemeral messages get an
          in-memory ID so streaming events can be correlated
        - If _should_skip_message() returns True, the message is not stored and will not have an ID
        - Always use message.get_id() or message.has_id() to safely check for ID existence
        - Never access message.id directly without checking if it exists first

        Args:
            message: The message to send
            id_: Optional message ID (used for event emission, not database storage)
            skip_db_update: If True, only update in-memory and send event, skip DB write.
                           Useful during streaming to avoid excessive DB round-trips.
                           Persistent messages must already have a stored ID;
                           ephemeral messages use their in-memory ID.

        Returns:
            Message: The stored message (with ID if stored in database, without ID if skipped)

        Raises:
            ValueError: If skip_db_update=True but message doesn't have an ID
        """
        if self._should_skip_message(message):
            return message

        if hasattr(message, "flow_id") and isinstance(message.flow_id, str):
            message.flow_id = UUID(message.flow_id)

        # Ensure required fields for message storage are set
        self._ensure_message_required_fields(message)

        from lfx.memory.flow_context import should_persist_messages

        # Ephemeral runs still need a stable ID to correlate streamed message
        # events. This ID stays in memory; astore_message skips the DB write.
        persist_messages = should_persist_messages()
        if not persist_messages and not message.has_id():
            message.id = nanoid.generate()

        # This path avoids DB round-trips during agent streaming. Persisting
        # runs require an existing stored ID; ephemeral runs use the ID above.
        if skip_db_update:
            if not message.has_id() and persist_messages:
                msg = (
                    "skip_db_update=True requires the message to already have an ID. "
                    "The message must have been stored in the database previously."
                )
                raise ValueError(msg)
            # Ephemeral runs use the in-memory ID assigned above, so their
            # streaming events remain correlated without a DB row.

            # Create a fresh Message instance for consistency with normal flow
            stored_message = await Message.create(**message.model_dump())
            self._stored_message_id = stored_message.get_id()
            # Still send the event to update the client in real-time
            # Note: If this fails, we don't need DB cleanup since we didn't write to DB
            await self._send_message_event(stored_message, id_=id_)
        else:
            # Normal flow: store/update in database
            stored_message = await self._store_message(message)

            # After _store_message, the message should always have an ID
            # but we use get_id() for safety
            self._stored_message_id = stored_message.get_id()
            try:
                complete_message = ""
                if (
                    self._should_stream_message(stored_message, message)
                    and message is not None
                    and message.text_stream is not None
                ):
                    complete_message, usage_data = await self._stream_message(message.text_stream, stored_message)
                    stored_message.text = complete_message
                    if complete_message:
                        stored_message.properties.state = "complete"
                    # Set usage data if captured from streaming
                    if usage_data:
                        stored_message.properties.usage = usage_data
                    stored_message = await self._update_stored_message(stored_message)
                    # Send a final add_message event with state="complete" and usage data
                    # This is needed for OpenAI Responses API to capture usage in streaming mode
                    await self._send_message_event(stored_message, id_=self._stored_message_id)
                else:
                    # Only send message event for non-streaming messages
                    await self._send_message_event(stored_message, id_=id_)
            except Exception:
                # remove the message from the database
                # Only delete if the message has an ID
                message_id = stored_message.get_id()
                if message_id:
                    await delete_message(id_=message_id)
                raise
        self.status = stored_message
        return stored_message

    async def _store_message(self, message: Message) -> Message:
        flow_id: str | None = None
        run_id: str | None = None
        user_id: str | None = None
        session_metadata = dict(message.session_metadata or {})
        if hasattr(self, "graph"):
            from lfx.memory.flow_context import resolve_message_owner_id

            # Convert UUID to str if needed
            flow_id = str(self.graph.flow_id) if self.graph.flow_id else None
            graph_run_id = str(self.graph.run_id) if self.graph.run_id else None
            run_id = graph_run_id
            # Stamp the message owner so chat-history retrieval can be scoped to it,
            # closing cross-user disclosure via session_id collision. On the serving
            # plane this is the end user (graph.end_user_id); otherwise the executing
            # user. The read path (_safe_graph_user_id) resolves identically so the
            # stored owner and the retrieval predicate always agree.
            owner_id = resolve_message_owner_id(self.graph)
            user_id = str(owner_id) if owner_id is not None else None
            if self.tracing_service:
                langfuse_tracer = self.tracing_service.get_tracer("langfuse")
                langfuse_trace_id = getattr(langfuse_tracer, "langfuse_trace_id", None)
                if langfuse_trace_id:
                    session_metadata["langfuse_trace_id"] = langfuse_trace_id
                if graph_run_id:
                    session_metadata["graph_run_id"] = graph_run_id
        if session_metadata:
            message.session_metadata = session_metadata
        if run_id and not getattr(message, "run_id", None):
            message.run_id = run_id
        stored_messages = await astore_message(message, flow_id=flow_id, run_id=run_id, user_id=user_id)
        if len(stored_messages) != 1:
            msg = "Only one message can be stored at a time."
            raise ValueError(msg)
        stored_message = stored_messages[0]
        return await Message.create(**stored_message.model_dump())

    async def _send_message_event(self, message: Message, id_: str | None = None, category: str | None = None) -> None:
        if hasattr(self, "_event_manager") and self._event_manager:
            # Use full model_dump() to include all Message fields (content_blocks, properties, etc.)
            data_dict = message.model_dump()

            # The message ID is stored in message.data["id"], which ends up in data_dict["data"]["id"]
            # But the frontend expects it at data_dict["id"], so we need to copy it to the top level
            message_id = id_ or data_dict.get("data", {}).get("id") or getattr(message, "id", None)
            if message_id and not data_dict.get("id"):
                data_dict["id"] = message_id

            category = category or data_dict.get("category", None)

            def _send_event():
                match category:
                    case "error":
                        self._event_manager.on_error(data=data_dict)
                    case "remove_message":
                        # Check if id exists in data_dict before accessing it
                        if "id" in data_dict:
                            self._event_manager.on_remove_message(data={"id": data_dict["id"]})
                        else:
                            # If no id, try to get it from the message object or id_ parameter
                            message_id = getattr(message, "id", None) or id_
                            if message_id:
                                self._event_manager.on_remove_message(data={"id": message_id})
                    case _:
                        self._event_manager.on_message(data=data_dict)

            await asyncio.to_thread(_send_event)

    def _should_stream_message(self, stored_message: Message, original_message: Message) -> bool:
        from lfx.memory.flow_context import should_persist_messages

        # An ephemeral (anonymous serving) run never stores messages, so the
        # stored message has no ID by design — that must not silently downgrade
        # the caller from token streaming to a single final message.
        return bool(
            hasattr(self, "_event_manager")
            and self._event_manager
            and (stored_message.has_id() or not should_persist_messages())
            and original_message.text_stream is not None
        )

    async def _update_stored_message(self, message: Message) -> Message:
        """Update the stored message."""
        if hasattr(self, "_vertex") and self._vertex is not None and hasattr(self._vertex, "graph"):
            flow_id = (
                UUID(self._vertex.graph.flow_id)
                if isinstance(self._vertex.graph.flow_id, str)
                else self._vertex.graph.flow_id
            )

            message.flow_id = flow_id

        from lfx.memory.flow_context import should_persist_messages

        if not should_persist_messages():
            # Ephemeral (anonymous serving) run: nothing was stored, so there is
            # no row to update — return the in-memory message unchanged.
            return message

        message_tables = await aupdate_messages(message)
        if not message_tables:
            msg = "Failed to update message"
            raise ValueError(msg)
        message_table = message_tables[0]
        return await Message.create(**message_table.model_dump())

    async def _stream_message(self, iterator: AsyncIterator | Iterator, message: Message) -> tuple[str, Usage | None]:
        """Stream message content from an iterator and capture usage metadata.

        Returns:
            tuple: (complete_message_text, Usage_or_none)
        """
        if not isinstance(iterator, AsyncIterator | Iterator):
            msg = "The message must be an iterator or an async iterator."
            raise TypeError(msg)

        # Get message ID safely - streaming requires an ID
        message_id = message.get_id()
        if not message_id:
            msg = "Message must have an ID to stream. Messages only have IDs after being stored in the database."
            raise ValueError(msg)

        if isinstance(iterator, AsyncIterator):
            return await self._handle_async_iterator(iterator, message_id, message)
        try:
            complete_message = ""
            first_chunk = True
            usage_data: Usage | None = None
            for chunk in iterator:
                complete_message = await self._process_chunk(
                    chunk.text if isinstance(chunk, BaseMessage) else chunk.content,
                    complete_message,
                    message_id,
                    message,
                    first_chunk=first_chunk,
                )
                first_chunk = False
                chunk_usage = extract_usage_from_chunk(chunk)
                usage_data = accumulate_usage(usage_data, chunk_usage)
        except Exception as e:
            raise StreamingError(cause=e, source=message.properties.source) from e
        else:
            return complete_message, usage_data

    async def _handle_async_iterator(
        self, iterator: AsyncIterator, message_id: str, message: Message
    ) -> tuple[str, Usage | None]:
        complete_message = ""
        first_chunk = True
        usage_data: Usage | None = None
        # Async iteration does not automatically call ``aclose`` when a consumer
        # breaks early.  Close the iterator here so scoped tracing callbacks (and
        # any provider-owned stream resources) are released on every exit path.
        async with aclosing(iterator):
            async for chunk in iterator:
                complete_message = await self._process_chunk(
                    chunk.text if isinstance(chunk, BaseMessage) else chunk.content,
                    complete_message,
                    message_id,
                    message,
                    first_chunk=first_chunk,
                )
                first_chunk = False
                chunk_usage = extract_usage_from_chunk(chunk)
                usage_data = accumulate_usage(usage_data, chunk_usage)
        return complete_message, usage_data

    async def _process_chunk(
        self, chunk: str, complete_message: str, message_id: str, message: Message, *, first_chunk: bool = False
    ) -> str:
        complete_message += chunk
        if self._event_manager:
            if first_chunk:
                # Send the initial message only on the first chunk
                msg_copy = message.model_copy(update={"properties": message.properties.model_copy(deep=True)})
                msg_copy.text = complete_message
                msg_copy.properties.state = "partial"
                await self._send_message_event(msg_copy, id_=message_id)
            await emit_token(
                self._event_manager.on_token,
                data={
                    "chunk": chunk,
                    "id": str(message_id),
                },
            )
        return complete_message

    async def send_error(
        self,
        exception: Exception,
        session_id: str,
        trace_name: str,
        source: Source,
    ) -> Message | None:
        """Send an error message to the frontend."""
        flow_id = self.graph.flow_id if hasattr(self, "graph") else None
        if not session_id:
            return None
        # AG-UI treats this first error event as terminal, before Vertex can enrich
        # the raised exception. Include the same diagnosis on the emitted message.
        from lfx.utils.flow_validation import explain_restricted_component_mismatch

        vertex_data = getattr(self._vertex, "data", None)
        context_note = (
            explain_restricted_component_mismatch(
                vertex_data.get("type"),
                vertex_data.get("node"),
                vertex=self._vertex,
            )
            if isinstance(vertex_data, Mapping)
            else None
        )
        error_message = ErrorMessage(
            flow_id=flow_id,
            exception=exception,
            session_id=session_id,
            trace_name=trace_name,
            source=source,
            context_note=context_note,
        )
        # The API sets the caller's error policy on the graph: True for the flow's
        # owner, False for anyone else (a public visitor, a signed-in non-owner, a
        # delegated caller). A runtime that never sets it, such as lfx serve, keeps
        # the full error for every failure except the typed ones below. A typed error
        # is redacted in the stream and in the component status under every policy
        # except the owner's; only the stored message keeps the full diagnostic.
        expose_error_details = getattr(getattr(self, "graph", None), "expose_error_details", None)
        client_error = None
        untyped_error = False
        if self._event_manager is not None and not expose_error_details:
            client_error = _delegated_client_error(exception)
            if client_error is None and expose_error_details is False:
                client_error = RuntimeError(_SAFE_COMPONENT_ERROR_MESSAGE)
                untyped_error = True
        if client_error is not None:
            # Never send policy keys, connection handles, a blocked model, the raw
            # error or a traceback to delegated/public consumers.
            if self._should_skip_message(error_message):
                return None

            def redacted_error_message(redacted_error: BaseException) -> ErrorMessage:
                return ErrorMessage(
                    flow_id=flow_id,
                    exception=redacted_error,
                    session_id=session_id,
                    trace_name=trace_name,
                    source=source,
                    include_traceback=False,
                )

            client_message = redacted_error_message(client_error)
            # The stored message keeps the full diagnostic when it lands under the
            # owner's flow. A public run stores it under the visitor's own virtual
            # flow ID instead, where the visitor can read it back and the owner
            # cannot, so that copy is redacted too. A failed build still logs the
            # full error on the server.
            message_to_store = (
                redacted_error_message(client_error)
                if _stores_under_visitor_flow_id(getattr(self, "graph", None))
                else error_message
            )
            self._ensure_message_required_fields(message_to_store)
            # An untyped error used to go through send_message, so its event keeps
            # what send_message gave it: an in-memory ID on an ephemeral run, and the
            # stored message's error flag. A stored error has error=False, which a v2
            # stream reads as a non-fatal notice and keeps out of a non-owner's chat.
            # Only the content changes.
            from lfx.memory.flow_context import should_persist_messages

            if untyped_error and not should_persist_messages() and not message_to_store.has_id():
                message_to_store.id = nanoid.generate()
            stored_message = await self._store_message(message_to_store)
            self._stored_message_id = stored_message.get_id()
            if untyped_error:
                client_message.error = stored_message.error
            await self._send_message_event(client_message, id_=self._stored_message_id)
            # The status reaches the same caller in the vertex's build data, for
            # example when the component handles the error and its vertex succeeds.
            self.status = client_message
            return stored_message
        await self.send_message(error_message)
        return error_message

    def _append_tool_to_outputs_map(self):
        self._outputs_map[TOOL_OUTPUT_NAME] = self._build_tool_output()
        # add a new input for the tool schema
        # self.inputs.append(self._build_tool_schema())

    def _build_tool_output(self) -> Output:
        return Output(name=TOOL_OUTPUT_NAME, display_name=TOOL_OUTPUT_DISPLAY_NAME, method="to_toolkit", types=["Tool"])

    def get_input_display_name(self, input_name: str) -> str:
        """Get the display name of an input.

        This is a public utility method that subclasses can use to get user-friendly
        display names for inputs when building error messages or UI elements.

        Usage:
            msg = f"Input {self.get_input_display_name(input_name)} not found"

        Args:
            input_name (str): The name of the input.

        Returns:
            str: The display name of the input, or the input name if not found.
        """
        if input_name in self._inputs:
            return getattr(self._inputs[input_name], "display_name", input_name)
        return input_name

    def get_output_display_name(self, output_name: str) -> str:
        """Get the display name of an output.

        This is a public utility method that subclasses can use to get user-friendly
        display names for outputs when building error messages or UI elements.

        Args:
            output_name (str): The name of the output.

        Returns:
            str: The display name of the output, or the output name if not found.
        """
        if output_name in self._outputs_map:
            return getattr(self._outputs_map[output_name], "display_name", output_name)
        return output_name

    def build_input_error_message(self, input_name: str, message: str) -> str:
        """Build an error message for an input.

        This is a public utility method that subclasses can use to create consistent,
        user-friendly error messages that reference inputs by their display names.
        The input name is placed at the beginning to ensure it's visible even if the message is truncated.

        Args:
            input_name (str): The name of the input.
            message (str): The error message.

        Returns:
            str: The formatted error message with display name.
        """
        display_name = self.get_input_display_name(input_name)
        return f"[Input: {display_name}] {message}"

    def build_output_error_message(self, output_name: str, message: str) -> str:
        """Build an error message for an output.

        This is a public utility method that subclasses can use to create consistent,
        user-friendly error messages that reference outputs by their display names.
        The output name is placed at the beginning to ensure it's visible even if the message is truncated.

        Args:
            output_name (str): The name of the output.
            message (str): The error message.

        Returns:
            str: The formatted error message with display name.
        """
        display_name = self.get_output_display_name(output_name)
        return f"[Output: {display_name}] {message}"

    def build_component_error_message(self, message: str) -> str:
        """Build an error message for the component.

        This is a public utility method that subclasses can use to create consistent,
        user-friendly error messages that reference the component by its display name.
        The component name is placed at the beginning to ensure it's visible even if the message is truncated.

        Args:
            message (str): The error message.

        Returns:
            str: The formatted error message with component display name.
        """
        return f"[Component: {self.display_name or self.__class__.__name__}] {message}"


# What a caller without detailed errors sees in place of a component's own error. It
# says nothing about the run, because a component may report an error it handled and
# then finish; the build's terminal error event says when the run itself failed.
_SAFE_COMPONENT_ERROR_MESSAGE = "A component reported an error."


def _stores_under_visitor_flow_id(graph: object) -> bool:
    """Whether this run stores its messages under the visitor's own virtual flow ID.

    A public run swaps ``flow_id`` for an ID derived from the visitor and keeps the real
    flow in ``source_flow_id``. The visitor can read messages stored there back through
    the shared playground history, and the flow's owner cannot.
    """
    source_flow_id = getattr(graph, "source_flow_id", None)
    return bool(source_flow_id) and str(source_flow_id) != str(getattr(graph, "flow_id", None))


def _delegated_client_error(exception: BaseException) -> BaseException | None:
    """The redacted error a delegated/public consumer sees, or ``None`` to send the original.

    Mirrors the API error policy (``langflow.api.utils.execution_errors``): the
    typed code, provider and hint cross; the connection handle, the blocked model
    and the traceback do not.
    """
    from lfx.integrations.errors import IntegrationError, _iter_errors
    from lfx.services.model_provider_policy import ModelProviderPolicyError

    errors = list(_iter_errors(exception))
    integration_error = next((error for error in errors if isinstance(error, IntegrationError)), None)
    if integration_error is not None:
        client_error = IntegrationError(
            "This flow could not use one of its connections.",
            hint=integration_error.hint,
            provider=integration_error.provider,
            http_status=integration_error.http_status,
            retryable=integration_error.retryable,
        )
        client_error.code = integration_error.code
        return client_error
    policy_error = next((error for error in errors if isinstance(error, ModelProviderPolicyError)), None)
    if policy_error is not None:
        return ModelProviderPolicyError(
            policy_error.provider_id,
            policy_error.purpose,
            message="This flow uses a model that is not enabled here. Ask an administrator to enable the model.",
        )
    return None


def _get_component_toolkit():
    from lfx.base.tools.component_tool import ComponentToolkit

    return ComponentToolkit
