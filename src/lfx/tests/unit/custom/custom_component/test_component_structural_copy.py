"""Unit tests for structural copying of component input/output definitions (#16310)."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from lfx.components.input_output.chat import ChatInput
from lfx.components.input_output.chat_output import ChatOutput
from lfx.components.models_and_agents.agent import AgentComponent
from lfx.custom.custom_component.component import Component, _copy_definition
from lfx.io import Output, StrInput
from pydantic import BaseModel, ConfigDict, PrivateAttr


class _ExtraAndPrivateModel(BaseModel):
    model_config = ConfigDict(extra="allow")
    name: str
    tags: list[str]
    nested: dict[str, list[int]]
    _secret_state: list[str] = PrivateAttr(default_factory=lambda: ["init"])


class _CustomDeepcopyModel(BaseModel):
    value: int

    def __deepcopy__(self, memo: dict[int, Any]) -> _CustomDeepcopyModel:
        return _CustomDeepcopyModel(value=self.value + 100)


class _NonCopyable:
    def __deepcopy__(self, memo: dict[int, Any]) -> Any:
        msg = "cannot deepcopy"
        raise TypeError(msg)


def test_structural_copy_preserves_fields_set_extras_and_private_state() -> None:
    original = _ExtraAndPrivateModel(
        name="demo",
        tags=["a", "b"],
        nested={"nums": [1, 2]},
        extra_list=["x"],
    )
    original._secret_state.append("private-item")

    copied = _copy_definition(original)

    assert copied is not original
    assert copied == original
    assert copied.model_fields_set == original.model_fields_set
    assert copied.model_extra == {"extra_list": ["x"]}
    assert copied._secret_state == ["init", "private-item"]

    # Mutating nested structures on the copy must not affect the original.
    copied.tags.append("c")
    copied.nested["nums"].append(3)
    copied.model_extra["extra_list"].append("y")
    copied._secret_state.append("mutated")

    assert original.tags == ["a", "b"]
    assert original.nested == {"nums": [1, 2]}
    assert original.model_extra == {"extra_list": ["x"]}
    assert original._secret_state == ["init", "private-item"]


def test_structural_copy_respects_custom_deepcopy_override() -> None:
    original = _CustomDeepcopyModel(value=7)
    copied = _copy_definition(original)
    assert isinstance(copied, _CustomDeepcopyModel)
    assert copied.value == 107


def test_registered_components_match_deepcopy_and_isolate_instances() -> None:
    for cls in (ChatInput, ChatOutput, AgentComponent):
        first = cls()
        second = cls()

        # Runtime maps stay separate from declared self.inputs / self.outputs.
        for inp in first.inputs:
            assert first._inputs[inp.name] is not inp
            assert first._inputs[inp.name] == deepcopy(inp)
            assert first._inputs[inp.name].model_fields_set == inp.model_fields_set
            assert first._inputs[inp.name] is not second._inputs[inp.name]

        for out in first.outputs:
            assert _copy_definition(out) == deepcopy(out)
            assert first._outputs_map[out.name] is not out
            assert first._outputs_map[out.name] == second._outputs_map[out.name]
            assert first._outputs_map[out.name] is not second._outputs_map[out.name]


def test_map_inputs_preserves_non_copyable_value_fallback() -> None:
    class _DummyComponent(Component):
        inputs = [StrInput(name="text", display_name="Text")]
        outputs = [Output(name="out", display_name="Out", method="run")]

        def run(self) -> str:
            return ""

    comp = _DummyComponent()
    non_copyable_input = StrInput(name="custom", display_name="Custom")
    non_copyable_input.value = _NonCopyable()  # type: ignore[assignment]

    comp.map_inputs([non_copyable_input])
    assert comp._inputs["custom"] is non_copyable_input
