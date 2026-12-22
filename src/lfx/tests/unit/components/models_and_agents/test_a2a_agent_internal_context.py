"""Regression tests for propagating parent context on internal A2A calls (#17250)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from lfx.components.models_and_agents.a2a_agent import A2AAgentComponent


async def test_run_target_isolated_propagates_request_vars_and_message_settings():
    parent = SimpleNamespace(
        context={"request_variables": {"REGION": "west"}},
        end_user_id="planner",
        persist_messages=False,
        session_id="orders",
        execution_principal="principal-1",
    )
    child = SimpleNamespace(
        context={},
        end_user_id=None,
        persist_messages=True,
    )
    comp = A2AAgentComponent(
        mode="Internal",
        agent_name_selected="Regional",
        input_value="Show queue settings",
        _user_id="user-1",
    )
    comp.graph = parent

    with patch("lfx.helpers.run_flow", new_callable=AsyncMock, return_value=[]) as mock_run:
        await comp._run_target_isolated(child, "flow-123")

    assert child.context["request_variables"] == {"REGION": "west"}
    assert child.context["request_variables"] is not parent.context["request_variables"]
    assert child.end_user_id == "planner"
    assert child.persist_messages is False
    mock_run.assert_awaited_once()
    assert mock_run.call_args.kwargs["session_id"] == "orders:a2a:flow-123"
    assert mock_run.call_args.kwargs["execution_principal"] == "principal-1"
