import pytest
from lfx.components.flow_controls.human_input import HumanInput
from lfx.components.flow_controls.loop import LoopComponent
from lfx.components.models_and_agents.agent_helpers.tool_approval import ToolApprovalMixin
from lfx.components.processing.converter import TypeConverterComponent
from lfx.components.processing.create_list import CreateListComponent
from lfx.components.processing.parser import ParserComponent
from lfx.exceptions.component import ComponentBuildError
from lfx.graph import Graph
from lfx.schema.message import Message


@pytest.fixture
def loop_with_human_input() -> Graph:
    items = CreateListComponent().set(texts=["Review this item"])
    loop = LoopComponent().set(data=items.create_list)
    parser = ParserComponent().set(input_data=loop.item_output, pattern="{text}", mode="Parser")
    human = HumanInput().set(prompt=parser.parse_combined_text)
    feedback = TypeConverterComponent().set(input_data=human.route_branch, output_type="JSON")
    loop.set(item=feedback.convert_to_data)
    output = LoopComponent().set(data=loop.done_output)
    return Graph(items, output)


async def test_streaming_loop_fails_when_human_input_requests_a_pause(loop_with_human_input: Graph):
    with pytest.raises(ComponentBuildError, match="Move the approval outside the Loop"):
        _ = [result async for result in loop_with_human_input.async_start()]


async def test_background_loop_fails_when_human_input_requests_a_pause(loop_with_human_input: Graph):
    loop_with_human_input.checkpointing_enabled = True
    with pytest.raises(ComponentBuildError, match="Move the approval outside the Loop"):
        await loop_with_human_input.process(fallback_to_env_vars=False)


async def test_loop_iteration_rejects_agent_tool_approval():
    async with Graph().create_subgraph(set()) as iteration:
        approval = ToolApprovalMixin()
        approval.graph = iteration
        with pytest.raises(ValueError, match="Move the approval outside the Loop"):
            approval._suspend_for_tool_approval({"kind": "tool_approval"}, Message(text="Partial output"))
