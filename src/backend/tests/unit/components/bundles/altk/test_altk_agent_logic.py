"""Saved ALTK source still imports and fails with actionable retirement guidance."""

import pytest
from lfx.base.agents.altk_base_agent import ALTKBaseAgentComponent
from lfx.components.altk.altk_agent import ALTKAgentComponent, get_parent_agent_inputs


async def test_legacy_component_subclass_loads_but_cannot_execute():
    # Saved components import these historical names before defining their class.
    from lfx.base.agents.altk_tool_wrappers import PostToolProcessingWrapper, PreToolValidationWrapper

    class SavedALTKAgent(ALTKBaseAgentComponent):
        name = "ALTK Agent"
        inputs = ALTKAgentComponent.inputs
        outputs = ALTKAgentComponent.outputs

        def configure_tool_pipeline(self):
            self.pipeline_manager.configure_wrappers([PostToolProcessingWrapper(), PreToolValidationWrapper()])

    component = SavedALTKAgent(input_value="Saved flow", tools=[])
    assert component.input_value == "Saved flow"
    with pytest.raises(RuntimeError, match=r"retired.*1\.13\.0"):
        await component.message_response()


def test_legacy_executor_inputs_still_present():
    names = [field.name for field in get_parent_agent_inputs()]
    assert "verbose" in names
    assert "max_iterations" in names
    assert "handle_parsing_errors" in names
    assert "agent_llm" not in names


def test_retired_node_keeps_exactly_its_historical_inputs():
    # Saved ALTK nodes are matched against this template, so inputs the Agent gains later must stay off it.
    assert [field.name for field in ALTKAgentComponent.inputs] == [
        "agent_llm",
        "model",
        "api_key",
        "base_url_ibm_watsonx",
        "project_id",
        "system_prompt",
        "context_id",
        "n_messages",
        "max_tokens",
        "format_instructions",
        "output_schema",
        "tools",
        "input_value",
        "handle_parsing_errors",
        "verbose",
        "max_iterations",
        "stream",
        "add_current_date_tool",
        "add_calculator_tool",
        "enable_tool_validation",
        "enable_post_tool_reflection",
        "response_processing_size_threshold",
    ]
