"""Approval on an Agent Tool Catalog action must count as HITL wherever a wired tool's approval does."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from lfx.run.hitl import NestedHITLUnsupportedError, raise_if_nested_hitl_unsupported, template_requests_approval


def _catalog(approval_actions: list[str], *, status: bool = True) -> dict:
    action = {
        "name": "fetch_content",
        "tags": ["fetch_content"],
        "status": status,
        "approval_actions": approval_actions,
    }
    return {"tool_catalog": {"value": [{"id": "row-1", "component_type": "URLComponent", "actions": [action]}]}}


def test_should_request_approval_when_a_catalog_action_has_approval_actions():
    assert template_requests_approval(_catalog(["approve", "reject"])) is True


def test_should_request_approval_when_the_catalog_action_is_switched_off():
    assert template_requests_approval(_catalog(["approve"], status=False)) is True


def test_should_request_approval_when_a_wired_row_has_approval_actions():
    template = {"tools_metadata": {"value": [{"name": "fetch_content", "approval_actions": ["approve"]}]}}
    assert template_requests_approval(template) is True


def test_should_not_request_approval_when_no_action_has_approval_actions():
    template = {**_catalog([]), "tools_metadata": {"value": [{"name": "x", "approval_actions": []}]}}
    assert template_requests_approval(template) is False


@pytest.mark.parametrize(
    "template",
    [
        None,
        "not a template",
        {"tool_catalog": "not a field"},
        {"tool_catalog": {"value": "not a list"}},
        {"tool_catalog": {"value": ["row", None, 3]}},
        {"tool_catalog": {"value": [{"id": "row-1"}]}},
        {"tool_catalog": {"value": [{"id": "row-1", "actions": {"approval_actions": ["approve"]}}]}},
        {"tool_catalog": {"value": [{"id": "row-1", "actions": ["action", None]}]}},
        {"tools_metadata": "not a field"},
    ],
)
def test_should_not_raise_when_tool_catalog_is_malformed(template):
    assert template_requests_approval(template) is False


def test_nested_run_is_refused_when_an_agent_catalog_action_needs_approval():
    agent = SimpleNamespace(id="agent", data={"type": "Agent", "node": {"template": _catalog(["approve"])}})
    graph = SimpleNamespace(vertices=[agent], successor_map={})

    with pytest.raises(NestedHITLUnsupportedError):
        raise_if_nested_hitl_unsupported(graph)


def test_nested_run_is_allowed_when_no_catalog_action_needs_approval():
    agent = SimpleNamespace(id="agent", data={"type": "Agent", "node": {"template": _catalog([])}})
    graph = SimpleNamespace(vertices=[agent], successor_map={})

    raise_if_nested_hitl_unsupported(graph)
