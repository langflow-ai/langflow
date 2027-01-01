"""The run supervisor restarts safe steps after transient failures and leaves everything else alone."""

from __future__ import annotations

import asyncio
import pickle
import threading
from typing import TYPE_CHECKING

import httpx
import pytest
from langchain_core.language_models import FakeListChatModel
from lfx.components.models_and_agents.language_model import LanguageModelComponent
from lfx.custom.custom_component.component import Component
from lfx.exceptions.component import ComponentBuildError
from lfx.graph.graph.base import Graph
from lfx.graph.supervisor import (
    AuditEvent,
    BoundedRestartPolicy,
    RestartDecision,
    RunSupervisor,
    StepFailure,
    StepStalledError,
    is_transient_error,
    supervisor_from_settings,
)
from lfx.io import MessageTextInput, Output
from lfx.schema.message import Message
from lfx.services.settings.base import Settings

if TYPE_CHECKING:
    from lfx.events.event_manager import EventManager


class Source(Component):
    name = "Source"
    outputs = [Output(display_name="Out", name="out", method="run_source")]
    runs = 0

    async def run_source(self) -> Message:
        self.runs += 1
        return Message(text="hello")


class Flaky(Component):
    """Raises the queued errors one by one, then succeeds."""

    name = "Flaky"
    inputs = [MessageTextInput(name="input_value", display_name="Input", required=False)]
    outputs = [Output(display_name="Out", name="out", method="run_flaky")]
    runs = 0

    async def before_failure(self) -> None: ...

    async def run_flaky(self) -> Message:
        self.runs += 1
        if self.failures:
            await self.before_failure()
            raise self.failures.pop(0)
        return Message(text=f"{self.input_value}!")


class Sink(Component):
    name = "Sink"
    inputs = [MessageTextInput(name="input_value", display_name="Input", required=False)]
    outputs = [Output(display_name="Out", name="out", method="run_sink")]
    runs = 0

    async def run_sink(self) -> Message:
        self.runs += 1
        return Message(text=str(self.input_value))


def _supervisor(**overrides) -> RunSupervisor:
    policy = overrides.pop("policy", None) or BoundedRestartPolicy(backoff_s=0)
    return RunSupervisor(policy=policy, **{"restartable_components": ["Flaky"], "sinks": (), **overrides})


def _graph(flaky: Component, supervisor: RunSupervisor | None) -> Graph:
    graph = Graph()
    graph.add_component(Source(_id="source"), "source")
    graph.add_component(flaky, "flaky")
    graph.add_component(Sink(_id="sink"), "sink")
    graph.add_component_edge("source", ("out", "input_value"), "flaky")
    graph.add_component_edge("flaky", ("out", "input_value"), "sink")
    graph.supervisor = supervisor
    graph.prepare()
    return graph


def _flaky(*failures: Exception, cls: type[Component] = Flaky) -> Component:
    component = cls(_id="flaky")
    component.failures = list(failures)
    component.started = asyncio.Event()
    return component


async def _run(graph: Graph, event_manager: EventManager | None = None) -> None:
    await graph.process(fallback_to_env_vars=False, event_manager=event_manager)


def _component(graph: Graph, vertex_id: str):
    return graph.get_vertex(vertex_id).custom_component


def _events(supervisor: RunSupervisor, vertex_id: str = "flaky") -> list[AuditEvent]:
    return [record.event for record in supervisor.history if record.vertex_id == vertex_id]


async def test_without_a_supervisor_a_transient_failure_fails_the_run():
    graph = _graph(_flaky(ConnectionError("reset")), None)

    with pytest.raises(ComponentBuildError, match="reset"):
        await _run(graph)

    assert graph.supervisor is None
    assert _component(graph, "flaky").runs == 1


async def test_restarts_only_the_failed_step_and_finishes_the_run():
    supervisor = _supervisor()
    graph = _graph(_flaky(ConnectionError("reset"), httpx.ReadTimeout("slow")), supervisor)

    await _run(graph)

    assert graph.get_vertex("sink").results["out"].text == "hello!"
    assert [_component(graph, name).runs for name in ("source", "flaky", "sink")] == [1, 3, 1]
    restart = [AuditEvent.FAILED, AuditEvent.ROLLED_BACK, AuditEvent.RESTARTED]
    assert _events(supervisor) == [*restart, *restart, AuditEvent.RECOVERED]
    assert _events(supervisor, "source") == []


async def test_async_start_is_supervised_too():
    supervisor = _supervisor()
    graph = _graph(_flaky(ConnectionError("reset")), supervisor)

    async for _ in graph.async_start():
        pass

    assert graph.get_vertex("sink").results["out"].text == "hello!"


async def test_gives_up_with_the_original_error_when_the_step_budget_is_used_up():
    supervisor = _supervisor(policy=BoundedRestartPolicy(max_restarts_per_step=1, backoff_s=0))
    graph = _graph(_flaky(*[ConnectionError(f"reset {n}") for n in range(5)]), supervisor)

    with pytest.raises(ComponentBuildError, match="reset 1"):
        await _run(graph)

    assert _component(graph, "flaky").runs == 2
    assert _component(graph, "sink").runs == 0
    assert supervisor.history[-1].reason == "step restart budget is used up"


async def test_parallel_steps_share_the_run_budget():
    supervisor = _supervisor(policy=BoundedRestartPolicy(max_restarts_per_run=1, backoff_s=0))
    graph = Graph()
    for name in ("first", "second"):
        component = Flaky(_id=name)
        component.failures = [ConnectionError("reset")]
        graph.add_component(component, name)
    graph.supervisor = supervisor
    graph.prepare()

    with pytest.raises(ComponentBuildError):
        await _run(graph)

    assert sum(record.event is AuditEvent.RESTARTED for record in supervisor.history) == 1
    assert sum(record.reason == "run restart budget is used up" for record in supervisor.history) == 1


async def test_a_new_run_gets_a_new_budget_and_history():
    supervisor = _supervisor(policy=BoundedRestartPolicy(max_restarts_per_run=1, backoff_s=0))
    for _ in range(2):
        graph = _graph(_flaky(ConnectionError("reset")), supervisor)
        graph.set_run_id()
        await _run(graph)
        assert sum(record.event is AuditEvent.RESTARTED for record in supervisor.history) == 1


@pytest.mark.parametrize(
    ("overrides", "failure", "reason"),
    [
        ({}, ValueError("bad input"), "error is not transient"),
        ({"restartable_components": []}, ConnectionError("reset"), "component type is not restartable"),
    ],
)
async def test_unsafe_or_permanent_failures_are_not_restarted(overrides, failure, reason):
    supervisor = _supervisor(**overrides)
    graph = _graph(_flaky(failure), supervisor)

    with pytest.raises(ComponentBuildError):
        await _run(graph)

    assert _component(graph, "flaky").runs == 1
    assert supervisor.history[-1].event is AuditEvent.GAVE_UP
    assert supervisor.history[-1].reason == reason


async def test_a_custom_policy_cannot_restart_a_component_outside_the_list():
    class AlwaysRestart:
        def decide(self, failure: StepFailure) -> RestartDecision:  # noqa: ARG002
            return RestartDecision(restart=True, reason="always")

    graph = _graph(_flaky(ValueError("bad")), _supervisor(policy=AlwaysRestart()))
    await _run(graph)
    assert _component(graph, "flaky").runs == 2

    graph = _graph(_flaky(ValueError("bad")), _supervisor(policy=AlwaysRestart(), restartable_components=[]))
    with pytest.raises(ComponentBuildError):
        await _run(graph)


async def test_a_broken_policy_or_sink_does_not_hide_the_step_error():
    class Broken:
        def decide(self, failure):
            raise RuntimeError(failure.vertex_id)

        async def write(self, record):
            raise RuntimeError(record.event)

    graph = _graph(_flaky(ConnectionError("reset")), _supervisor(policy=Broken(), sinks=(Broken(),)))
    with pytest.raises(ComponentBuildError, match="reset"):
        await _run(graph)


async def test_runtime_inputs_survive_a_restart():
    graph = _graph(_flaky(), _supervisor())
    component = Flaky(_id="solo")
    component.failures = [ConnectionError("reset")]
    graph.add_component(component, "solo")
    graph.prepare()
    graph.get_vertex("solo").update_raw_params({"input_value": "from the request"}, overwrite=True)

    await _run(graph)

    assert graph.get_vertex("solo").results["out"].text == "from the request!"


async def test_mutated_runtime_message_input_is_restored_for_the_next_attempt():
    from lfx.inputs.inputs import MessageInput

    seen = []

    class MutatesInput(Component):
        name = "MutatesInput"
        inputs = [MessageInput(name="input_value", display_name="Input")]
        outputs = [Output(display_name="Out", name="out", method="run")]

        async def run(self) -> Message:
            seen.append(self.input_value.text)
            self.input_value.text = f"{self.input_value.text} changed"
            if len(seen) == 1:
                msg = "reset"
                raise ConnectionError(msg)
            return self.input_value

    graph = Graph()
    graph.add_component(MutatesInput(_id="mutates"), "mutates")
    graph.supervisor = _supervisor(restartable_components=["MutatesInput"])
    graph.prepare()
    graph.get_vertex("mutates").update_raw_params({"input_value": Message(text="original")}, overwrite=True)

    await _run(graph)

    assert seen == ["original", "original"]
    assert graph.get_vertex("mutates").results["out"].text == "original changed"


async def test_mutated_runtime_table_cells_are_restored_for_the_next_attempt():
    from lfx.inputs.inputs import DataFrameInput
    from lfx.schema.dataframe import Table

    seen = []

    class MutatesTable(Component):
        name = "MutatesTable"
        inputs = [DataFrameInput(name="table", display_name="Table")]
        outputs = [Output(display_name="Out", name="out", method="run")]

        async def run(self) -> Message:
            cell = self.table.at[0, "items"]
            seen.append(list(cell))
            cell.append("changed")
            if len(seen) == 1:
                msg = "reset"
                raise ConnectionError(msg)
            return Message(text=",".join(cell))

    graph = Graph()
    graph.add_component(MutatesTable(_id="mutates"), "mutates")
    graph.supervisor = _supervisor(restartable_components=["MutatesTable"])
    graph.prepare()
    table = Table([{"items": ["original"]}])
    graph.get_vertex("mutates").update_raw_params({"table": table}, overwrite=True)

    await _run(graph)

    assert seen == [["original"], ["original"]]
    assert graph.get_vertex("mutates").results["out"].text == "original,changed"


def test_a_table_cell_with_an_opaque_object_refuses_a_snapshot():
    from lfx.graph.supervisor.supervisor import _StepCheckpoint
    from lfx.schema.dataframe import Table

    graph = Graph()
    graph.add_component(_flaky(), "flaky")
    graph.supervisor = _supervisor()
    graph.prepare()
    vertex = graph.get_vertex("flaky")
    vertex.update_raw_params({"input_value": Table([{"opaque": threading.Lock()}])}, overwrite=True)

    checkpoint = _StepCheckpoint.take(graph, vertex)

    assert checkpoint.unsafe_reason == "runtime inputs cannot be restored safely"


async def test_a_checkpoint_restore_failure_preserves_the_original_error_cause(monkeypatch):
    from lfx.graph.supervisor.supervisor import _StepCheckpoint

    def fail_restore(self, vertex):  # noqa: ARG001
        msg = "restore failed"
        raise RuntimeError(msg)

    monkeypatch.setattr(_StepCheckpoint, "restore", fail_restore)
    provider_error = ValueError("provider")
    step_error = ConnectionError("reset")
    step_error.__cause__ = provider_error
    supervisor = _supervisor()
    graph = _graph(_flaky(step_error), supervisor)

    with pytest.raises(ComponentBuildError) as excinfo:
        await _run(graph)

    chain = []
    error = excinfo.value
    while error is not None:
        chain.append(error)
        error = error.__cause__
    assert step_error in chain
    assert provider_error in chain
    assert supervisor.history[-1].reason == "runtime inputs cannot be restored safely"


async def test_a_streaming_runtime_input_refuses_a_restart():
    from lfx.inputs.inputs import MessageInput

    class Fails(Component):
        name = "Fails"
        inputs = [MessageInput(name="input_value", display_name="Input")]
        outputs = [Output(display_name="Out", name="out", method="run")]
        runs = 0

        async def run(self) -> Message:
            self.runs += 1
            msg = "reset"
            raise ConnectionError(msg)

    streaming = Message(text="original")
    streaming.text = iter(["chunk"])
    supervisor = _supervisor(restartable_components=["Fails"])
    graph = Graph()
    graph.add_component(Fails(_id="fails"), "fails")
    graph.supervisor = supervisor
    graph.prepare()
    graph.get_vertex("fails").update_raw_params({"input_value": streaming}, overwrite=True)

    with pytest.raises(ComponentBuildError):
        await _run(graph)

    assert _component(graph, "fails").runs == 1
    assert supervisor.history[-1].event is AuditEvent.GAVE_UP
    assert supervisor.history[-1].reason == "runtime inputs cannot be restored safely"


def test_runtime_checkpoint_preserves_graph_references_and_opaque_objects():
    from lfx.graph.supervisor.supervisor import _StepCheckpoint

    graph = _graph(_flaky(), _supervisor())
    vertex = graph.get_vertex("flaky")
    vertex.update_raw_params({"input_value": "x"}, overwrite=True)
    source = graph.get_vertex("source")
    opaque = threading.Lock()
    vertex.raw_params["source"] = source
    vertex.raw_params["opaque"] = opaque

    checkpoint = _StepCheckpoint.take(graph, vertex)
    checkpoint.restore(vertex)

    assert vertex.raw_params["source"] is source
    assert vertex.raw_params["opaque"] is opaque


async def test_a_step_that_already_sent_a_message_is_not_restarted():
    class Talkative(Flaky):
        async def before_failure(self) -> None:
            await self.send_message(Message(text="partial", sender="AI", sender_name="AI", session_id="s"))

        def _should_skip_message(self, message) -> bool:  # noqa: ARG002
            return False

    supervisor = _supervisor()
    graph = _graph(_flaky(ConnectionError("reset"), cls=Talkative), supervisor)
    graph.persist_messages = False

    with pytest.raises(ComponentBuildError):
        await _run(graph)

    assert _component(graph, "flaky").runs == 1
    assert supervisor.history[-1].reason == "step already sent a message"


async def test_a_message_sent_while_unwinding_is_not_restarted_or_double_charged():
    class SendsOnUnwind(Flaky):
        async def build_results(self):
            try:
                return await super().build_results()
            finally:
                await self.send_message(Message(text="partial", sender="AI", sender_name="AI", session_id="s"))

        def _should_skip_message(self, message) -> bool:  # noqa: ARG002
            return False

    class CountingPolicy:
        calls = 0

        def decide(self, failure):  # noqa: ARG002
            self.calls += 1
            return RestartDecision(restart=True, reason="always")

    policy = CountingPolicy()
    supervisor = _supervisor(policy=policy)
    graph = _graph(_flaky(ConnectionError("reset"), cls=SendsOnUnwind), supervisor)
    graph.persist_messages = False

    with pytest.raises(ComponentBuildError):
        await _run(graph)

    assert _component(graph, "flaky").runs == 1
    assert policy.calls == 1
    assert supervisor.history[-1].event is AuditEvent.GAVE_UP
    assert supervisor.history[-1].reason == "step already sent a message"
    assert not [record for record in supervisor.history if record.event is AuditEvent.RESTARTED]


async def test_a_step_that_already_stopped_a_branch_is_not_restarted():
    class Router(Flaky):
        async def before_failure(self) -> None:
            self.stop("out")

    supervisor = _supervisor()
    graph = _graph(_flaky(ConnectionError("reset"), cls=Router), supervisor)

    with pytest.raises(ComponentBuildError):
        await _run(graph)

    assert supervisor.history[-1].reason == "step already changed the run's routing"


@pytest.mark.parametrize("supervised", [True, False])
async def test_the_user_sees_an_error_message_only_when_the_failure_is_final(supervised, monkeypatch):
    reported = []

    async def record_error(self, exception, **_kwargs):  # noqa: ARG001
        reported.append(str(exception))

    monkeypatch.setattr(Component, "send_error", record_error)
    failures = [ConnectionError("first"), ConnectionError("second")]
    policy = BoundedRestartPolicy(max_restarts_per_step=1, backoff_s=0)
    graph = _graph(_flaky(*failures), _supervisor(policy=policy) if supervised else None)

    with pytest.raises(ComponentBuildError):
        await _run(graph)

    assert reported == (["second"] if supervised else ["first"])


class Stalls(Flaky):
    async def run_flaky(self) -> Message:
        self.runs += 1
        self.started.set()
        if self.runs == 1:
            await asyncio.Event().wait()
        return Message(text="awake")


async def test_a_stalled_step_is_probed_stopped_and_restarted():
    supervisor = _supervisor(probe_interval_s=0.02, step_timeout_s=0.2)
    graph = _graph(_flaky(cls=Stalls), supervisor)

    await _run(graph)

    events = _events(supervisor)
    assert events[0] is AuditEvent.PROBE
    assert [event for event in events if event is not AuditEvent.PROBE] == [
        AuditEvent.FAILED,
        AuditEvent.ROLLED_BACK,
        AuditEvent.RESTARTED,
        AuditEvent.RECOVERED,
    ]
    assert graph.get_vertex("sink").results["out"].text == "awake"


async def test_the_step_timeout_does_not_apply_to_other_components():
    class Slow(Flaky):
        async def run_flaky(self) -> Message:
            await asyncio.sleep(0.1)
            return Message(text="slow")

    graph = _graph(_flaky(cls=Slow), _supervisor(step_timeout_s=0.01, restartable_components=[]))
    await _run(graph)
    assert graph.get_vertex("sink").results["out"].text == "slow"


async def test_a_stalled_thread_is_not_restarted():
    release = threading.Event()

    class Blocks(Flaky):
        def run_flaky(self) -> Message:
            self.runs += 1
            release.wait(5)
            return Message(text="late")

    supervisor = _supervisor(step_timeout_s=0.05)
    graph = _graph(_flaky(cls=Blocks), supervisor)
    try:
        with pytest.raises(StepStalledError):
            await _run(graph)
    finally:
        release.set()

    assert _component(graph, "flaky").runs == 1
    assert supervisor.history[-1].reason == "stalled step may still be running in a thread"


@pytest.mark.parametrize("stream", [False, True])
async def test_a_stalled_executor_backed_model_is_not_restarted(stream):
    from langchain_core.language_models.chat_models import BaseChatModel
    from langchain_core.messages import AIMessage, AIMessageChunk
    from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult

    release = threading.Event()
    calls = []

    class ExecutorChatModel(BaseChatModel):
        @property
        def _llm_type(self) -> str:
            return "executor-chat-model"

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):  # noqa: ARG002
            calls.append(1)
            release.wait(5)
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content="late"))])

        async def _astream(self, messages, stop=None, run_manager=None, **kwargs):  # noqa: ARG002
            yield ChatGenerationChunk(message=AIMessageChunk(content="streamed"))

    class Model(LanguageModelComponent):
        name = "LanguageModelComponent"

        def build_model(self):
            return ExecutorChatModel()

    supervisor = RunSupervisor(
        policy=BoundedRestartPolicy(backoff_s=0),
        restartable_components=["LanguageModelComponent"],
        step_timeout_s=0.05,
        sinks=(),
    )
    graph = Graph()
    graph.add_component(Model(_id="model").set(input_value="question", stream=stream), "model")
    graph.add_component(Sink(_id="sink"), "sink")
    graph.add_component_edge("model", ("text_output", "input_value"), "sink")
    graph.supervisor = supervisor
    graph.prepare()

    try:
        with pytest.raises(StepStalledError):
            await _run(graph)
    finally:
        release.set()

    assert len(calls) == 1
    assert supervisor.history[-1].event is AuditEvent.GAVE_UP
    assert "executor" in supervisor.history[-1].reason


@pytest.mark.parametrize("stream", [False, True])
async def test_a_stalled_native_async_model_is_restarted(stream):
    from langchain_core.language_models.chat_models import BaseChatModel
    from langchain_core.messages import AIMessage
    from langchain_core.outputs import ChatGeneration, ChatResult

    calls = []

    class NativeAsyncChatModel(BaseChatModel):
        @property
        def _llm_type(self) -> str:
            return "native-async-chat-model"

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):  # noqa: ARG002
            raise AssertionError

        async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):  # noqa: ARG002
            calls.append(1)
            if len(calls) == 1:
                await asyncio.Event().wait()
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content="awake"))])

    class Model(LanguageModelComponent):
        name = "LanguageModelComponent"

        def build_model(self):
            return NativeAsyncChatModel()

    supervisor = RunSupervisor(
        policy=BoundedRestartPolicy(backoff_s=0),
        restartable_components=["LanguageModelComponent"],
        step_timeout_s=0.05,
        sinks=(),
    )
    graph = Graph()
    graph.add_component(Model(_id="model").set(input_value="question", stream=stream), "model")
    graph.add_component(Sink(_id="sink"), "sink")
    graph.add_component_edge("model", ("text_output", "input_value"), "sink")
    graph.supervisor = supervisor
    graph.prepare()

    await _run(graph)

    assert len(calls) == 2
    assert graph.get_vertex("sink").results["out"].text == "awake"


async def test_cancelling_the_run_is_not_a_failure():
    supervisor = _supervisor(step_timeout_s=30)
    graph = _graph(_flaky(cls=Stalls), supervisor)
    task = asyncio.create_task(_run(graph))
    async with asyncio.timeout(5):
        await _component(graph, "flaky").started.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert _component(graph, "flaky").runs == 1
    assert _events(supervisor) == []
    assert not [t for t in asyncio.all_tasks() if t.get_name() == "run-supervisor-probe" and not t.cancelling()]


async def test_audit_records_never_carry_the_error_text():
    records = []

    class Collect:
        async def write(self, record):
            records.append(record.model_dump_json())

    graph = _graph(_flaky(ConnectionError("secret-token")), _supervisor(sinks=(Collect(),)))
    await _run(graph)

    assert records
    assert not any("secret-token" in record for record in records)
    assert any('"error_type":"ConnectionError"' in record for record in records)


async def test_a_real_language_model_step_recovers_with_the_default_list():
    calls = []

    class BusyOnce(FakeListChatModel):
        def _call(self, *args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise _http_error(503)
            return super()._call(*args, **kwargs)

    class Model(LanguageModelComponent):
        name = "LanguageModelComponent"

        def build_model(self):
            return BusyOnce(responses=["answer"])

    supervisor = RunSupervisor(policy=BoundedRestartPolicy(backoff_s=0), sinks=())
    graph = Graph()
    model = Model(_id="model").set(input_value="question")
    graph.add_component(model, "model")
    graph.add_component(Sink(_id="sink"), "sink")
    graph.add_component_edge("model", ("text_output", "input_value"), "sink")
    graph.supervisor = supervisor
    graph.prepare()

    await _run(graph)

    assert len(calls) == 2
    assert graph.get_vertex("sink").results["out"].text == "answer"


async def test_a_subgraph_shares_its_parents_supervisor():
    supervisor = _supervisor()
    graph = _graph(_flaky(), supervisor)
    async with graph.create_subgraph({"flaky"}) as subgraph:
        assert subgraph.supervisor is supervisor


async def test_a_subgraph_resolves_the_parents_supervisor_before_copying(monkeypatch):
    from lfx.services.deps import get_settings_service

    settings = get_settings_service().settings
    monkeypatch.setattr(settings, "run_supervisor_enabled", True)
    monkeypatch.setattr(settings, "run_supervisor_restartable_components", ["Flaky"])
    monkeypatch.setattr(settings, "run_supervisor_backoff_s", 0)
    graph = Graph()
    graph.add_component(_flaky(), "flaky")
    graph.prepare()
    assert graph.supervisor is None
    assert not graph._supervisor_resolved

    async with graph.create_subgraph({"flaky"}) as subgraph:
        assert subgraph.supervisor is not None
        assert subgraph.supervisor is graph.supervisor
        assert subgraph._supervisor_resolved


def test_a_restored_graph_does_not_keep_the_supervisor():
    graph = Graph()
    graph.set_run_id()
    graph.supervisor = _supervisor()
    restored = pickle.loads(pickle.dumps(graph))  # noqa: S301
    assert restored.supervisor is None


def _wrapped(cause: Exception) -> Exception:
    error = ValueError("provider failed")
    error.__cause__ = cause
    return error


def _http_error(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://example.test")
    return httpx.HTTPStatusError("failed", request=request, response=httpx.Response(status, request=request))


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (TimeoutError(), True),
        (_wrapped(ConnectionResetError()), True),
        (_wrapped(httpx.ConnectError("refused")), True),
        (_wrapped(_http_error(429)), True),
        (_wrapped(_http_error(503)), True),
        (_wrapped(_http_error(401)), False),
        (httpx.UnsupportedProtocol("ftp"), False),
        (ValueError("bad"), False),
    ],
)
def test_transient_errors(error, expected):
    assert is_transient_error(error) is expected


def _transport_with_cause(cause: BaseException) -> Exception:
    error = ConnectionError("reset")
    error.__cause__ = cause
    return error


def test_transport_error_wrapping_an_http_status_is_not_always_transient():
    assert is_transient_error(_transport_with_cause(_http_error(401))) is False
    assert is_transient_error(_transport_with_cause(_http_error(503))) is True
    assert is_transient_error(_transport_with_cause(httpx.UnsupportedProtocol("ftp"))) is False


def test_http_status_inside_an_exception_group_is_inspected():
    assert is_transient_error(ExceptionGroup("mcp", [_http_error(401)])) is False  # noqa: F821
    assert is_transient_error(ExceptionGroup("mcp", [_http_error(429)])) is True  # noqa: F821
    assert is_transient_error(ExceptionGroup("mcp", [httpx.ConnectError("refused")])) is True  # noqa: F821


def test_permanent_transport_error_vetoes_a_transient_group_member():
    group = ExceptionGroup("mcp", [_http_error(503), httpx.UnsupportedProtocol("ftp")])  # noqa: F821
    assert is_transient_error(group) is False

    nested = ExceptionGroup(  # noqa: F821
        "outer",
        [ExceptionGroup("inner", [_http_error(503), httpx.LocalProtocolError("bad")])],  # noqa: F821
    )
    assert is_transient_error(nested) is False


def test_root_error_type_stops_on_a_cyclic_cause_chain():
    from lfx.graph.supervisor.supervisor import _root_error_type

    self_caused = ConnectionError("loop")
    self_caused.__cause__ = self_caused
    assert _root_error_type(self_caused) == "ConnectionError"

    first = ValueError("first")
    second = RuntimeError("second")
    first.__cause__ = second
    second.__cause__ = first
    assert _root_error_type(first) == "RuntimeError"


def test_backoff_doubles_up_to_the_limit():
    policy = BoundedRestartPolicy(max_restarts_per_step=9, backoff_s=1, max_backoff_s=5)
    delays = [policy.decide(StepFailure("v", "T", TimeoutError(), restarts, 0)).delay_s for restarts in range(4)]
    assert delays == [1, 2, 4, 5]


class NeverRestart:
    def decide(self, failure):  # noqa: ARG002
        return RestartDecision(restart=False, reason="never")


def test_the_supervisor_is_off_by_default():
    assert supervisor_from_settings(Settings()) is None


def test_settings_configure_the_supervisor(monkeypatch):
    monkeypatch.setenv("LANGFLOW_RUN_SUPERVISOR_ENABLED", "true")
    monkeypatch.setenv("LANGFLOW_RUN_SUPERVISOR_RESTARTABLE_COMPONENTS", "Prompt,URLComponent")
    monkeypatch.setenv("LANGFLOW_RUN_SUPERVISOR_MAX_RESTARTS_PER_STEP", "4")
    monkeypatch.setenv("LANGFLOW_RUN_SUPERVISOR_STEP_TIMEOUT_S", "90")

    supervisor = supervisor_from_settings(Settings())

    assert supervisor.restartable_components == {"Prompt", "URLComponent"}
    assert supervisor.policy.max_restarts_per_step == 4
    assert supervisor.step_timeout_s == 90


def test_settings_load_a_custom_policy(monkeypatch):
    monkeypatch.setenv("LANGFLOW_RUN_SUPERVISOR_ENABLED", "true")
    monkeypatch.setenv("LANGFLOW_RUN_SUPERVISOR_POLICY", f"{__name__}:NeverRestart")
    assert isinstance(supervisor_from_settings(Settings()).policy, NeverRestart)


@pytest.mark.parametrize(("path", "error"), [("no_colon", ValueError), ("builtins:dict", TypeError)])
def test_a_bad_policy_path_is_rejected(path, error, monkeypatch):
    monkeypatch.setenv("LANGFLOW_RUN_SUPERVISOR_ENABLED", "true")
    monkeypatch.setenv("LANGFLOW_RUN_SUPERVISOR_POLICY", path)
    with pytest.raises(error, match="run_supervisor_policy"):
        supervisor_from_settings(Settings())


def test_settings_reject_a_backoff_above_its_limit(monkeypatch):
    monkeypatch.setenv("LANGFLOW_RUN_SUPERVISOR_BACKOFF_S", "60")
    with pytest.raises(ValueError, match="run_supervisor_max_backoff_s"):
        Settings()


async def test_a_graph_picks_the_supervisor_up_from_settings(monkeypatch):
    from lfx.services.deps import get_settings_service

    settings = get_settings_service().settings
    monkeypatch.setattr(settings, "run_supervisor_enabled", True)
    monkeypatch.setattr(settings, "run_supervisor_restartable_components", ["Flaky"])
    monkeypatch.setattr(settings, "run_supervisor_backoff_s", 0)
    graph = _graph(_flaky(ConnectionError("reset")), None)

    await _run(graph)

    assert graph.get_vertex("sink").results["out"].text == "hello!"
    assert AuditEvent.RECOVERED in _events(graph.supervisor)
