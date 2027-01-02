import asyncio
from uuid import UUID, uuid4, uuid5

import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langflow.services.database.models.flow.model import Flow
from langflow.services.database.models.traces.model import SpanTable, SpanType
from langflow.services.deps import get_tracing_service
from langflow.services.tracing.span_sorting import LANGFLOW_SPAN_NAMESPACE
from lfx.components.flow_controls.loop import LoopComponent
from lfx.custom.custom_component.component import Component
from lfx.graph import Graph
from lfx.io import HandleInput, Output
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame
from lfx.services.deps import session_scope
from sqlmodel import select


@pytest.fixture(autouse=True)
def deactivate_tracing(monkeypatch):
    # Override the backend suite's default for these tracing integration tests.
    monkeypatch.setenv("LANGFLOW_DEACTIVATE_TRACING", "false")
    monkeypatch.setenv("LANGFLOW_NATIVE_TRACING", "true")


class TraceLoopEcho(Component):
    display_name = "Trace Loop Echo"
    inputs = [HandleInput(name="row", display_name="Row", input_types=["Data"])]
    outputs = [Output(name="echo", display_name="Echo", method="build_echo")]

    async def build_echo(self) -> Data:
        text = self.row.text
        reply = AIMessage(
            content=f"Echo {text}",
            usage_metadata={"input_tokens": len(text), "output_tokens": 1, "total_tokens": len(text) + 1},
        )
        response = await FakeMessagesListChatModel(responses=[reply]).ainvoke(
            text, config={"callbacks": self.get_langchain_callbacks()}
        )
        return Data(text=response.text)


@pytest.mark.usefixtures("client")
async def test_native_trace_records_each_loop_build():
    flow_id = uuid4()
    async with session_scope() as session:
        session.add(Flow(id=flow_id, name="Native trace loop"))

    rows = ["one", "second", "third"]
    loop = LoopComponent(_id="LoopComponent-trace")
    loop.set(data=DataFrame([Data(text=row) for row in rows]))
    echo = TraceLoopEcho(_id="TraceLoopEcho-body")
    echo.set(row=loop.item_output)
    loop.set(item=echo.build_echo)

    get_tracing_service()
    graph = Graph(loop, echo, flow_id=str(flow_id), flow_name="Native trace loop")
    async for _ in graph.async_start():
        pass
    await asyncio.gather(*graph._end_trace_tasks)

    run_id = UUID(graph.run_id)
    async with session_scope() as session:
        spans = (await session.exec(select(SpanTable).where(SpanTable.trace_id == run_id))).all()

    builds = sorted(
        (span for span in spans if span.name == echo.display_name),
        key=lambda span: span.start_time,
    )
    assert len(builds) == len(rows)
    assert builds[0].id == uuid5(LANGFLOW_SPAN_NAMESPACE, f"{run_id}-{echo.get_id()}")
    llm_spans = {span.parent_span_id: span for span in spans if span.span_type == SpanType.LLM}
    assert set(llm_spans) == {build.id for build in builds}
    for build, row in zip(builds, rows, strict=True):
        assert build.inputs["row"]["data"]["text"] == row
        assert build.outputs["echo"]["data"]["text"] == f"Echo {row}"
        assert build.attributes["gen_ai.usage.input_tokens"] == len(row)
        llm = llm_spans[build.id]
        assert llm.inputs["messages"][0][0]["content"] == row
        assert build.start_time <= llm.start_time <= llm.end_time <= build.end_time


@pytest.mark.usefixtures("client")
async def test_native_trace_replaces_first_build_on_resume():
    flow_id, run_id = uuid4(), uuid4()
    async with session_scope() as session:
        session.add(Flow(id=flow_id, name="Resumable trace"))

    tracing = get_tracing_service()
    component = TraceLoopEcho()
    trace_name = "Resumed component"
    for value in ("paused", "resumed"):
        await tracing.start_tracers(run_id, "Resumable trace", None, None, flow_id=str(flow_id))
        async with tracing.trace_component(component, trace_name, {"value": value}):
            tracing.set_outputs(trace_name, {"value": value})
        await tracing.end_tracers({})

    async with session_scope() as session:
        spans = (await session.exec(select(SpanTable).where(SpanTable.trace_id == run_id))).all()
    assert len(spans) == 1
    assert spans[0].id == uuid5(LANGFLOW_SPAN_NAMESPACE, f"{run_id}-{trace_name}")
    assert spans[0].inputs == {"value": "resumed"}
    assert spans[0].outputs == {"value": "resumed"}
