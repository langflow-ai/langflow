"""A component that fails inside a Loop body follows the caller's error policy.

The Loop runs its body in a subgraph but streams the body's events to the caller of
the outer graph. A public visitor or a signed-in non-owner must not get the body
component's raw error or server traceback through that stream.
"""

import asyncio
import json

import pytest
from lfx.components.flow_controls.loop import LoopComponent
from lfx.components.input_output import ChatOutput
from lfx.custom.custom_component.component import Component
from lfx.events.event_manager import create_default_event_manager
from lfx.exceptions.component import ComponentBuildError
from lfx.graph.graph.base import Graph
from lfx.io import DataInput, Output
from lfx.memory.flow_context import reset_messages_persist, set_messages_persist
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame

_RAW_ERROR = "/srv/app/secret.py: connection refused"


class _FailingBody(Component):
    display_name = "Failing Body"
    name = "FailingBody"
    inputs = [DataInput(name="item", display_name="Item")]
    outputs = [Output(display_name="Out", name="out", method="build_out")]

    def build_out(self) -> Data:
        raise RuntimeError(_RAW_ERROR)


async def _error_events_by_source(*, expose_error_details: bool) -> dict[str, str]:
    loop = LoopComponent(_id="loop").set(data=DataFrame([Data(text="a")]))
    body = _FailingBody(_id="body").set(item=loop.item_output)
    loop.set(item=body.build_out)
    chat_output = ChatOutput(_id="chat_output").set(input_value=loop.done_output)
    graph = Graph(loop, chat_output)
    graph.session_id = "session"
    # What the API sets on the outer graph for this caller.
    graph.expose_error_details = expose_error_details

    sent: list[dict] = []
    event_manager = create_default_event_manager(asyncio.Queue())
    event_manager.register_event("on_error", "error", callback=lambda manager, event_type, data: sent.append(data))  # noqa: ARG005
    token = set_messages_persist(False)
    try:
        with pytest.raises(ComponentBuildError):
            async for _ in graph.async_start(event_manager=event_manager):
                pass
    finally:
        reset_messages_persist(token)
    return {((event.get("properties") or {}).get("source") or {}).get("id"): json.dumps(event) for event in sent}


@pytest.mark.asyncio
async def test_loop_body_error_hides_details_from_a_caller_without_detailed_errors():
    events = await _error_events_by_source(expose_error_details=False)

    assert "body" in events, events
    for payload in events.values():
        assert _RAW_ERROR not in payload
        assert "Traceback" not in payload


@pytest.mark.asyncio
async def test_loop_body_error_keeps_details_for_a_caller_with_detailed_errors():
    events = await _error_events_by_source(expose_error_details=True)

    assert _RAW_ERROR in events["body"]
    assert "Traceback" in events["body"]
