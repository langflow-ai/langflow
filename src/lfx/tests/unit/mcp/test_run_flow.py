"""run_flow reads a failed run's stream to its end, so Langflow finishes the run and records its trace."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import pytest

FLOW = "11111111-1111-4111-8111-111111111111"


class _Stream:
    """A /run event stream that records whether the caller read it to the end."""

    def __init__(self, events: list[dict[str, Any]]) -> None:
        self.events = events
        self.read_to_end = False

    async def __call__(self, *_args: Any, **_kwargs: Any):
        for event in self.events:
            yield event
        self.read_to_end = True


def _client(stream: _Stream) -> MagicMock:
    client = MagicMock()
    client.stream_post = stream
    return client


async def test_a_failed_run_is_read_to_the_end_and_reports_the_first_error() -> None:
    from lfx.mcp.server import run_flow

    stream = _Stream(
        [
            {"event": "add_message", "data": {"text": "hi"}},
            {"event": "error", "data": {"text": "Error code: 401 - invalid_api_key"}},
            {"event": "error", "data": {"error": "Error running graph"}},
        ]
    )
    with (
        patch("lfx.mcp.server._get_client", return_value=_client(stream)),
        pytest.raises(RuntimeError, match="401 - invalid_api_key"),
    ):
        await run_flow(flow_id=FLOW, input_value="hi")

    assert stream.read_to_end


async def test_a_successful_run_returns_the_end_result() -> None:
    from lfx.mcp.server import run_flow

    stream = _Stream([{"event": "end", "data": {"result": {"outputs": ["ok"]}}}])
    with patch("lfx.mcp.server._get_client", return_value=_client(stream)):
        result = await run_flow(flow_id=FLOW, input_value="hi")

    assert result == {"outputs": ["ok"]}


async def test_a_stream_that_breaks_after_an_error_still_reports_that_error() -> None:
    import httpx
    from lfx.mcp.server import run_flow

    async def broken(*_args: Any, **_kwargs: Any):
        yield {"event": "error", "data": {"text": "Error code: 401 - invalid_api_key"}}
        msg = "read timed out"
        raise httpx.ReadTimeout(msg)

    client = MagicMock()
    client.stream_post = broken
    with (
        patch("lfx.mcp.server._get_client", return_value=client),
        pytest.raises(RuntimeError, match="401 - invalid_api_key"),
    ):
        await run_flow(flow_id=FLOW, input_value="hi")
