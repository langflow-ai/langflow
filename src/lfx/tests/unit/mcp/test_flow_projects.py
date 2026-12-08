"""Unit tests for project handling in lfx.mcp.server."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

OWNED_PROJECT_ID = "11111111-1111-1111-1111-111111111111"
SHARED_PROJECT_ID = "22222222-2222-2222-2222-222222222222"
OTHER_PROJECT_ID = "33333333-3333-3333-3333-333333333333"
FLOW_ID = "44444444-4444-4444-4444-444444444444"


def _make_client() -> AsyncMock:
    client = AsyncMock()
    client.get = AsyncMock()
    client.post = AsyncMock()
    client.patch = AsyncMock()
    return client


async def test_move_flow_rejects_shared_project_before_patching() -> None:
    from lfx.mcp.server import move_flow

    client = _make_client()
    client.get.return_value = [
        {"id": OWNED_PROJECT_ID, "name": "Mine", "is_owner": True},
        {"id": SHARED_PROJECT_ID, "name": "Shared", "is_owner": False},
    ]

    with (
        patch("lfx.mcp.server._get_client", return_value=client),
        pytest.raises(ValueError, match="Cannot move a flow into shared project"),
    ):
        await move_flow(FLOW_ID, SHARED_PROJECT_ID)

    client.patch.assert_not_awaited()


async def test_move_flow_allows_project_when_is_owner_is_omitted() -> None:
    from lfx.mcp.server import move_flow

    client = _make_client()
    client.get.return_value = [{"id": OWNED_PROJECT_ID, "name": "LegacyServerProject"}]
    client.patch.return_value = {"id": FLOW_ID, "name": "Moved", "folder_id": OWNED_PROJECT_ID}

    with patch("lfx.mcp.server._get_client", return_value=client):
        result = await move_flow(FLOW_ID, OWNED_PROJECT_ID)

    assert result == {"id": FLOW_ID, "name": "Moved", "project_id": OWNED_PROJECT_ID}
    client.patch.assert_awaited_once_with(f"/flows/{FLOW_ID}", json_data={"folder_id": OWNED_PROJECT_ID})


async def test_move_flow_raises_when_server_lands_flow_in_different_project() -> None:
    from lfx.mcp.server import move_flow

    client = _make_client()
    client.get.return_value = [{"id": OWNED_PROJECT_ID, "name": "Target", "is_owner": True}]
    client.patch.return_value = {"id": FLOW_ID, "name": "Moved", "folder_id": OTHER_PROJECT_ID}

    with (
        patch("lfx.mcp.server._get_client", return_value=client),
        pytest.raises(ValueError, match=f"{OTHER_PROJECT_ID}.*{OWNED_PROJECT_ID}"),
    ):
        await move_flow(FLOW_ID, OWNED_PROJECT_ID)


async def test_empty_project_id_is_rejected_without_calling_write_routes() -> None:
    from lfx.mcp.server import create_flow, duplicate_flow, list_flows, move_flow

    client = _make_client()
    client.get.return_value = {
        "id": FLOW_ID,
        "name": "Source",
        "description": "",
        "folder_id": OWNED_PROJECT_ID,
        "data": {"nodes": [], "edges": []},
    }

    with patch("lfx.mcp.server._get_client", return_value=client):
        with pytest.raises(ValueError, match="not a valid UUID"):
            await move_flow(FLOW_ID, "")
        with pytest.raises(ValueError, match="not a valid UUID"):
            await create_flow("Empty", project_id="")
        with pytest.raises(ValueError, match="not a valid UUID"):
            await list_flows(project_id="")
        with pytest.raises(ValueError, match="not a valid UUID"):
            await duplicate_flow(FLOW_ID, project_id="")

    client.post.assert_not_awaited()
    client.patch.assert_not_awaited()


async def test_duplicate_flow_without_project_id_falls_back_when_source_folder_is_unlisted() -> None:
    from lfx.mcp.server import duplicate_flow

    client = _make_client()
    source_flow = {
        "id": FLOW_ID,
        "name": "SharedFlow",
        "description": "from another user",
        "folder_id": OTHER_PROJECT_ID,
        "data": {"nodes": [], "edges": []},
    }

    async def fake_get(path: str) -> object:
        if path == f"/flows/{FLOW_ID}":
            return source_flow
        if path == "/projects/":
            return [{"id": OWNED_PROJECT_ID, "name": "Starter Project", "is_owner": True}]
        msg = f"Unexpected GET {path}"
        raise AssertionError(msg)

    client.get.side_effect = fake_get
    client.post.return_value = {
        "id": "55555555-5555-5555-5555-555555555555",
        "name": "SharedFlow (copy)",
        "description": "from another user",
        "folder_id": OWNED_PROJECT_ID,
    }

    with patch("lfx.mcp.server._get_client", return_value=client):
        copy = await duplicate_flow(FLOW_ID)

    assert copy["project_id"] == OWNED_PROJECT_ID
    posted_body = client.post.call_args.kwargs["json_data"]
    assert "folder_id" not in posted_body


async def test_get_flow_info_returns_project_id() -> None:
    from lfx.mcp.server import get_flow_info

    client = _make_client()
    client.get.return_value = {
        "id": FLOW_ID,
        "name": "InProject",
        "description": "",
        "folder_id": OWNED_PROJECT_ID,
        "data": {"nodes": [], "edges": []},
    }

    with patch("lfx.mcp.server._get_client", return_value=client):
        info = await get_flow_info(FLOW_ID)

    assert info["id"] == FLOW_ID
    assert info["project_id"] == OWNED_PROJECT_ID
