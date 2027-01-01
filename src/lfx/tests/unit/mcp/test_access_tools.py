"""create_api_key: server-set name, mandatory expiry, shown once, always asks in Claude Code."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from lfx.mcp.server import client_scope
from lfx.mcp.tools._common import ToolCallError

from tests.unit.mcp.fake_langflow import FakeLangflow, api_error


def test_key_names_carry_the_prefix_the_label_and_the_date() -> None:
    from lfx.mcp.tools.access import key_name

    now = datetime(2026, 12, 14, 23, 59, tzinfo=timezone.utc)

    assert key_name("  call   my flow ", now) == "mcp-agent: call my flow (2026-12-14)"
    assert key_name("", now) == "mcp-agent (2026-12-14)"
    assert len(key_name("x" * 500, now)) < 90


def test_key_names_drop_control_and_direction_characters() -> None:
    from lfx.mcp.tools.access import key_name

    now = datetime(2026, 12, 14, tzinfo=timezone.utc)

    assert key_name("read\u202eonly\u200b key\x07", now) == "mcp-agent: readonly key (2026-12-14)"
    assert key_name("ci", now, prefix="langflow-assistant") == "langflow-assistant: ci (2026-12-14)"


async def test_create_api_key_always_sets_an_expiry() -> None:
    from lfx.mcp.tools.access import create_api_key

    fake = FakeLangflow().on("POST", "/api_key/", lambda request: {"id": "k1", "api_key": "sk-new", **request.json})
    async with client_scope(fake):
        result = await create_api_key("ci", expires_in_days=7)

    body = fake.sent("POST", "/api_key/")[0].json
    expires = datetime.fromisoformat(body["expires_at"])
    days = (expires - datetime.now(timezone.utc)).total_seconds() / 86400
    assert 6.9 < days <= 7
    assert body["name"].startswith("mcp-agent: ci (")
    assert result["api_key"] == "sk-new"
    assert "Shown once" in result["note"]


async def test_a_restricted_key_gets_an_explanation() -> None:
    from lfx.mcp.tools.access import create_api_key

    fake = FakeLangflow().on("POST", "/api_key/", api_error(403, "Restricted API keys cannot manage credentials"))
    async with client_scope(fake):
        with pytest.raises(ToolCallError, match="restricted keys cannot"):
            await create_api_key()


async def test_the_tool_asks_every_time_in_claude_code() -> None:
    from lfx.mcp.server import mcp

    tool = next(t for t in await mcp.list_tools() if t.name == "create_api_key")

    assert tool.meta == {"anthropic/requiresUserInteraction": True}
    assert tool.annotations.destructiveHint is False
    assert tool.annotations.idempotentHint is False
