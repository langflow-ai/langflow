from __future__ import annotations

from typing import TYPE_CHECKING, Any, NoReturn, cast

from lfx.graph.edge.auto_convert import (
    AUTO_CONVERT_KEY,
    AutoConvert,
    AutoConvertError,
    auto_convert_problem,
    convertible_type,
    parse_auto_convert,
)
from lfx.graph.edge.field_mapping import (
    FIELD_MAPPING_KEY,
    FieldMapping,
    FieldMappingError,
    field_label,
    is_structured_output,
    mapping_fallback_problem,
    mapping_loop_problem,
    mapping_target_problem,
    parse_field_mapping,
)
from lfx.graph.edge.schema import EdgeData, LoopTargetHandleDict, SourceHandle, TargetHandle, TargetHandleDict
from lfx.log.logger import logger
from lfx.schema.schema import INPUT_FIELD_NAME

if TYPE_CHECKING:
    from lfx.graph.vertex.base import Vertex

# Type migrations for backward compatibility
# Maps old type names to new type names
TYPE_MIGRATIONS: dict[str, str] = {
    "Data": "JSON",
    "DataFrame": "Table",
}


def types_compatible(output_types: list[str], input_types: list[str]) -> bool:
    """Check if output types are compatible with input types, considering type migrations.

    Args:
        output_types: List of output type names from source handle
        input_types: List of input type names from target handle

    Returns:
        True if any output type matches any input type (directly or via migration)
    """
    for output_type in output_types:
        # Get the migrated version of the output type
        migrated_output = TYPE_MIGRATIONS.get(output_type, output_type)

        for input_type in input_types:
            # Get the migrated version of the input type
            migrated_input = TYPE_MIGRATIONS.get(input_type, input_type)

            # Check all possible combinations using sets for cleaner comparison
            if input_type in {output_type, migrated_output} or migrated_input in {output_type, migrated_output}:
                return True
    return False


class Edge:
    def __init__(self, source: Vertex, target: Vertex, edge: EdgeData):
        self.source_id: str = source.id if source else ""
        self.target_id: str = target.id if target else ""
        self.valid_handles: bool = False
        self.target_param: str | None = None
        self._target_handle: TargetHandleDict | str | None = None
        self._data = edge.copy()
        self.is_cycle = False
        self.field_mapping: FieldMapping | None = None
        self.auto_convert: AutoConvert | None = None
        if data := edge.get("data", {}):
            self._source_handle = data.get("sourceHandle", {})
            self._target_handle = cast("TargetHandleDict", data.get("targetHandle", {}))
            self.source_handle: SourceHandle = SourceHandle(**self._source_handle)
            if isinstance(self._target_handle, dict):
                try:
                    if "name" in self._target_handle:
                        self.target_handle: TargetHandle = TargetHandle.from_loop_target_handle(
                            cast("LoopTargetHandleDict", self._target_handle)
                        )
                    elif data.get(FIELD_MAPPING_KEY) is not None and self._target_handle.get("inputTypes", []) is None:
                        # A mapped field may be a plain text, number, or true/false input,
                        # which declares no input types of its own.
                        self.target_handle = TargetHandle.model_validate({**self._target_handle, "inputTypes": []})
                    else:
                        self.target_handle = TargetHandle(**self._target_handle)
                except Exception as e:
                    if "inputTypes" in self._target_handle and self._target_handle["inputTypes"] is None:
                        # Check if self._target_handle['fieldName']
                        if hasattr(target, "custom_component"):
                            display_name = getattr(target.custom_component, "display_name", "")
                            msg = (
                                f"Component {display_name} field '{self._target_handle['fieldName']}' "
                                "might not be a valid input."
                            )
                            raise ValueError(msg) from e
                        msg = (
                            f"Field '{self._target_handle['fieldName']}' on {target.display_name} "
                            "might not be a valid input."
                        )
                        raise ValueError(msg) from e
                    raise

            else:
                msg = "Target handle is not a dictionary"
                raise ValueError(msg)
            self.target_param = self.target_handle.field_name
            self.field_mapping = self._parse_field_mapping(data.get(FIELD_MAPPING_KEY), source, target)
            if self.field_mapping is None:
                # A field mapping already converts the field it reads.
                self.auto_convert = self._parse_auto_convert(data.get(AUTO_CONVERT_KEY), source, target)
            # validate handles
            self.validate_handles(source, target)
        else:
            # Logging here because this is a breaking change
            logger.error("Edge data is empty")
            self._source_handle = edge.get("sourceHandle", "")  # type: ignore[assignment]
            self._target_handle = edge.get("targetHandle", "")  # type: ignore[assignment]
            # 'BaseLoader;BaseOutputParser|documents|PromptTemplate-zmTlD'
            # target_param is documents
            if isinstance(self._target_handle, str):
                self.target_param = self._target_handle.split("|")[1]
                self.source_handle = None  # type: ignore[assignment]
                self.target_handle = None  # type: ignore[assignment]
            else:
                msg = "Target handle is not a string"
                raise ValueError(msg)
        # Validate in __init__ to fail fast
        self.validate_edge(source, target)

    def to_data(self):
        return self._data

    def _field_label(self, target) -> str:
        return field_label(target.data.get("node", {}).get("template", {}), self.target_param)

    def _parse_field_mapping(self, raw, source, target) -> FieldMapping | None:
        if raw is None:
            return None
        try:
            return parse_field_mapping(raw)
        except FieldMappingError as e:
            msg = (
                f"The field mapping on the connection from {source.display_name} into "
                f"{self._field_label(target)} on {target.display_name} is not valid: {e}."
            )
            raise ValueError(msg) from e

    def _parse_auto_convert(self, raw, source, target) -> AutoConvert | None:
        if raw is None:
            return None
        try:
            return parse_auto_convert(raw)
        except AutoConvertError as e:
            self._raise_unconvertible(source, target, str(e), cause=e)

    def validate_handles(self, source, target) -> None:
        if isinstance(self._source_handle, str) or self.source_handle.base_classes:
            if self.field_mapping is not None:
                self._raise_unmappable(source, target, "the connection uses a legacy format")
            if self.auto_convert is not None:
                self._raise_unconvertible(source, target, "the connection uses a legacy format")
            self._legacy_validate_handles(source, target)
        elif self.field_mapping is not None:
            self._validate_mapped_handles(source, target)
        elif self.auto_convert is not None:
            self._validate_converted_handles(source, target)
        else:
            self._validate_handles(source, target)

    def _raise_unmappable(self, source, target, reason: str) -> NoReturn:
        msg = (
            f"Cannot map a field from {source.display_name} into {self._field_label(target)} "
            f"on {target.display_name}: {reason}."
        )
        raise ValueError(msg)

    def _raise_unconvertible(self, source, target, reason: str, *, cause: Exception | None = None) -> NoReturn:
        msg = (
            f"Cannot automatically convert the value from {source.display_name} into "
            f"{self._field_label(target)} on {target.display_name}: {reason}."
        )
        raise ValueError(msg) from cause

    def _validate_converted_handles(self, source, target) -> None:
        """Check a converted edge by what can be converted, not by matching type names."""
        if self.auto_convert is None:
            return
        if source.data.get("node", {}).get("template", {}).get("_type") != "Component":
            # Only a ComponentVertex reads results per edge, which is where the value is converted.
            self._raise_unconvertible(source, target, f"{source.display_name} is a legacy component")
        output = self._source_output(source)
        problem = auto_convert_problem(
            self.auto_convert,
            output=output,
            output_types=output.get("types") if output else self.source_handle.output_types,
            target_handle=cast("dict[str, Any]", self._target_handle),
        )
        if problem:
            self._raise_unconvertible(source, target, problem)
        self.valid_handles = True

    def _source_output(self, source) -> dict | None:
        return next((output for output in source.outputs if output.get("name") == self.source_handle.name), None)

    def _validate_mapped_handles(self, source, target) -> None:
        """Check a mapped edge by what can be mapped, not by matching type names.

        A mapping reads one field out of a JSON or Table output and converts it for
        the input, so a JSON output may feed a text, number, or true/false input.
        """
        if source.data.get("node", {}).get("template", {}).get("_type") != "Component":
            # Only a ComponentVertex reads results per edge, which is where the mapping is applied.
            self._raise_unmappable(source, target, f"{source.display_name} is a legacy component")
        output = self._source_output(source)
        output_label = (output or {}).get("display_name") or self.source_handle.name or "source"
        # An edge into or out of a component in a loop is a CycleEdge, but its value is
        # still read through _get_result, so only the two edges a loop hands over itself
        # are refused.
        loop_problem = mapping_loop_problem(output, self._target_handle, output_label=output_label)
        if loop_problem:
            self._raise_unmappable(source, target, loop_problem)
        output_types = output.get("types") if output else self.source_handle.output_types
        if not is_structured_output(output_types):
            self._raise_unmappable(
                source, target, f"its {output_label} output is not JSON or a Table, so it has no fields to map"
            )
        node = target.data.get("node", {})
        field = node.get("template", {}).get(self.target_param)
        problem = mapping_target_problem(field, node_tool_mode=bool(node.get("tool_mode")))
        if problem is None and self.field_mapping is not None:
            problem = mapping_fallback_problem(field, self.field_mapping)
        if problem:
            self._raise_unmappable(source, target, problem)
        self.valid_handles = True

    def _validate_handles(self, source, target) -> None:
        if self.target_handle.input_types is None:
            # Backward compatibility: old flows may have Data/DataFrame types
            self.valid_handles = types_compatible(
                self.source_handle.output_types, [self.target_handle.type] if self.target_handle.type else []
            )
        elif self.target_handle.type is None:
            # ! This is not a good solution
            # This is a loop edge
            # If the target_handle.type is None, it means it's a loop edge
            # and we should check if the source_handle.output_types is not empty
            # and if the target_handle.input_types is empty or if any of the source_handle.output_types
            # is in the target_handle.input_types
            self.valid_handles = bool(self.source_handle.output_types) and (
                not self.target_handle.input_types
                or types_compatible(self.source_handle.output_types, self.target_handle.input_types)
            )

        elif self.source_handle.output_types is not None:
            # Backward compatibility: old flows may have Data/DataFrame types
            self.valid_handles = types_compatible(
                self.source_handle.output_types, self.target_handle.input_types
            ) or types_compatible(
                self.source_handle.output_types, [self.target_handle.type] if self.target_handle.type else []
            )

        if not self.valid_handles:
            logger.debug(self.source_handle)
            logger.debug(self.target_handle)
            msg = f"Edge between {source.display_name} and {target.display_name} has invalid handles"
            raise ValueError(msg)

    def _legacy_validate_handles(self, source, target) -> None:
        if self.target_handle.input_types is None:
            # Backward compatibility: old flows may have Data/DataFrame types
            self.valid_handles = types_compatible(
                self.source_handle.base_classes, [self.target_handle.type] if self.target_handle.type else []
            )
        else:
            # Backward compatibility: old flows may have Data/DataFrame types
            self.valid_handles = types_compatible(
                self.source_handle.base_classes, self.target_handle.input_types
            ) or types_compatible(
                self.source_handle.base_classes, [self.target_handle.type] if self.target_handle.type else []
            )
        if not self.valid_handles:
            logger.debug(self.source_handle)
            logger.debug(self.target_handle)
            msg = f"Edge between {source.vertex_type} and {target.vertex_type} has invalid handles"
            raise ValueError(msg)

    def __setstate__(self, state):
        self.source_id = state["source_id"]
        self.target_id = state["target_id"]
        self.target_param = state["target_param"]
        self.source_handle = state.get("source_handle")
        self.target_handle = state.get("target_handle")
        self._source_handle = state.get("_source_handle")
        self._target_handle = state.get("_target_handle")
        self._data = state.get("_data")
        self.valid_handles = state.get("valid_handles")
        self.source_types = state.get("source_types")
        self.target_reqs = state.get("target_reqs")
        self.matched_type = state.get("matched_type")
        self.field_mapping = state.get("field_mapping")
        self.auto_convert = state.get("auto_convert")

    def validate_edge(self, source, target) -> None:
        # If the self.source_handle has base_classes, then we are using the legacy
        # way of defining the source and target handles
        if isinstance(self._source_handle, str) or self.source_handle.base_classes:
            self._legacy_validate_edge(source, target)
        elif self.field_mapping is not None:
            self._validate_mapped_edge(source)
        elif self.auto_convert is not None:
            self._validate_converted_edge(source)
        else:
            self._validate_edge(source, target)

    def _validate_mapped_edge(self, source) -> None:
        # _validate_mapped_handles has already checked both ends. Record the
        # structured type that carries the mapped field.
        self.source_types = [output for output in source.outputs if output["name"] == self.source_handle.name]
        output_types = [t for output in self.source_types for t in output["types"]] or self.source_handle.output_types
        self.valid = True
        self.matched_type = next((t for t in output_types if is_structured_output([t])), None)

    def _validate_converted_edge(self, source) -> None:
        # _validate_converted_handles has already checked both ends.
        self.source_types = [output for output in source.outputs if output["name"] == self.source_handle.name]
        output_types = [t for output in self.source_types for t in output["types"]] or self.source_handle.output_types
        self.valid = True
        self.matched_type = next((t for t in output_types if convertible_type([t])), None)

    def _validate_edge(self, source, target) -> None:
        # Validate that the outputs of the source node are valid inputs
        # for the target node
        # .outputs is a list of Output objects as dictionaries
        # meaning: check for "types" key in each dictionary
        self.source_types = [output for output in source.outputs if output["name"] == self.source_handle.name]

        # Check if this is an loop input (loop target handle with output_types)
        is_loop_input = hasattr(self.target_handle, "input_types") and self.target_handle.input_types
        loop_input_types = []

        if is_loop_input:
            # For loop inputs, use the configured input_types
            # (which already includes original type + loop_types from frontend)
            loop_input_types = list(self.target_handle.input_types)
            # Backward compatibility: old flows may have Data/DataFrame types
            self.valid = any(types_compatible(output["types"], loop_input_types) for output in self.source_types)
            # Find the first matching type (considering migrations)
            self.matched_type = next(
                (
                    output_type
                    for output in self.source_types
                    for output_type in output["types"]
                    if types_compatible([output_type], loop_input_types)
                ),
                None,
            )
        else:
            # Standard validation for regular inputs
            self.target_reqs = target.required_inputs + target.optional_inputs
            # Both lists contain strings and sometimes a string contains the value we are
            # looking for e.g. comgin_out=["Chain"] and target_reqs=["LLMChain"]
            # so we need to check if any of the strings in source_types is in target_reqs
            # Backward compatibility: old flows may have Data/DataFrame types
            self.valid = any(types_compatible(output["types"], self.target_reqs) for output in self.source_types)
            # Update the matched type to be the first found match (considering migrations)
            self.matched_type = next(
                (
                    output_type
                    for output in self.source_types
                    for output_type in output["types"]
                    if types_compatible([output_type], self.target_reqs)
                ),
                None,
            )

        no_matched_type = self.matched_type is None
        if no_matched_type:
            logger.debug(self.source_types)
            logger.debug(self.target_reqs if not is_loop_input else loop_input_types)
            msg = f"Edge between {source.vertex_type} and {target.vertex_type} has no matched type."
            raise ValueError(msg)

    def _legacy_validate_edge(self, source, target) -> None:
        # Validate that the outputs of the source node are valid inputs
        # for the target node
        self.source_types = source.output
        self.target_reqs = target.required_inputs + target.optional_inputs
        # Both lists contain strings and sometimes a string contains the value we are
        # looking for e.g. comgin_out=["Chain"] and target_reqs=["LLMChain"]
        # so we need to check if any of the strings in source_types is in target_reqs
        # Use types_compatible for migration support
        self.valid = types_compatible(self.source_types, self.target_reqs)
        # Get what type of input the target node is expecting (considering migrations)

        self.matched_type = next(
            (output for output in self.source_types if types_compatible([output], self.target_reqs)),
            None,
        )
        no_matched_type = self.matched_type is None
        if no_matched_type:
            logger.debug(self.source_types)
            logger.debug(self.target_reqs)
            msg = f"Edge between {source.vertex_type} and {target.vertex_type} has no matched type"
            raise ValueError(msg)

    def __repr__(self) -> str:
        if (hasattr(self, "source_handle") and self.source_handle) and (
            hasattr(self, "target_handle") and self.target_handle
        ):
            source_name = self.source_handle.name
            if (mapping := getattr(self, "field_mapping", None)) is not None:
                source_name = f"{source_name}:{mapping.display_path}"
            return f"{self.source_id} -[{source_name}->{self.target_handle.field_name}]-> {self.target_id}"
        return f"{self.source_id} -[{self.target_param}]-> {self.target_id}"

    def __hash__(self) -> int:
        return hash(self.__repr__())

    def __eq__(self, /, other: object) -> bool:
        if not isinstance(other, Edge):
            return False
        return (
            self._source_handle == other._source_handle
            and self._target_handle == other._target_handle
            and self.target_param == other.target_param
            and getattr(self, "field_mapping", None) == getattr(other, "field_mapping", None)
        )

    def __str__(self) -> str:
        return self.__repr__()


class CycleEdge(Edge):
    def __init__(self, source: Vertex, target: Vertex, raw_edge: EdgeData):
        super().__init__(source, target, raw_edge)
        self.is_fulfilled = False  # Whether the contract has been fulfilled.
        self.result: Any = None
        self.is_cycle = True
        source.has_cycle_edges = True
        target.has_cycle_edges = True

    async def honor(self, source: Vertex, target: Vertex) -> None:
        """Fulfills the contract by setting the result of the source vertex to the target vertex's parameter.

        If the edge is runnable, the source vertex is run with the message text and the target vertex's
        root_field param is set to the
        result. If the edge is not runnable, the target vertex's parameter is set to the result.
        :param message: The message object to be processed if the edge is runnable.
        """
        if self.is_fulfilled:
            return

        if not source.built:
            # The system should be read-only, so we should not be building vertices
            # that are not already built.
            msg = f"Source vertex {source.id} is not built."
            raise ValueError(msg)

        if self.matched_type == "Text":
            self.result = source.built_result
        else:
            self.result = source.built_object

        target.params[self.target_param] = self.result
        self.is_fulfilled = True

    async def get_result_from_source(self, source: Vertex, target: Vertex):
        # Fulfill the contract if it has not been fulfilled.
        if not self.is_fulfilled:
            await self.honor(source, target)

        # If the target vertex is a power component we log messages
        if (
            target.vertex_type == "ChatOutput"
            and isinstance(target.params.get(INPUT_FIELD_NAME), str | dict)
            and target.params.get("message") == ""
        ):
            return self.result
        return self.result

    def __repr__(self) -> str:
        str_repr = super().__repr__()
        # Add a symbol to show this is a cycle edge
        return f"{str_repr} 🔄"
