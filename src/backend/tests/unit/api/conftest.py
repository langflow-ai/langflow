"""Fixtures shared by the api tests: file upload storage spies and saved Agent flows."""

from collections.abc import AsyncIterator, Awaitable, Callable
from uuid import uuid4

import pytest
from langflow.services.database.models.flow.model import Flow
from langflow.services.deps import get_storage_service
from lfx.services.deps import session_scope


@pytest.fixture(name="save_file_spy")
def save_file_spy_fixture(monkeypatch, files_client):  # noqa: ARG001
    """Record every file name handed to the storage layer, through ``save_file`` or ``save_upload_stream``.

    Rejecting an upload must happen before anything is written, so the upload tests
    assert on this list rather than on the status code alone. Plain uploads stream through
    ``save_upload_stream``; ``save_file`` still takes appends and content read up front.
    """
    # langflow and lfx each ship an unrelated LocalStorageService and either can be live,
    # so spy on the instance the started app hands to its routes, not on a named class.
    storage_service = get_storage_service()
    saved_file_names: list[str] = []
    original_save_file = storage_service.save_file

    async def recording_save_file(flow_id: str, file_name: str, data: bytes, *, append: bool = False) -> None:
        saved_file_names.append(file_name)
        await original_save_file(flow_id, file_name, data, append=append)

    monkeypatch.setattr(storage_service, "save_file", recording_save_file)

    original_save_upload_stream = storage_service.save_upload_stream

    # **kwargs forwards S3's optional md5 without passing it to services that don't take one.
    async def recording_save_upload_stream(flow_id: str, file_name: str, chunks: AsyncIterator[bytes], **kwargs) -> int:
        saved_file_names.append(file_name)
        return await original_save_upload_stream(flow_id, file_name, chunks, **kwargs)

    monkeypatch.setattr(storage_service, "save_upload_stream", recording_save_upload_stream)
    return saved_file_names


@pytest.fixture
async def save_catalog_agent_flow(
    client, created_api_key, logged_in_headers
) -> AsyncIterator[Callable[[list[dict]], Awaitable[str]]]:
    """Save a flow holding one real Agent node (``Agent-1``) with the given Tool Catalog rows; return its id."""
    response = await client.get("api/v1/all", headers=logged_in_headers)
    assert response.status_code == 200, response.text
    agent = next(category["Agent"] for category in response.json().values() if "Agent" in category)
    flow_ids = []

    async def save(rows: list[dict]) -> str:
        template = {**agent["template"], "tool_catalog": {**agent["template"]["tool_catalog"], "value": rows}}
        node = {"id": "Agent-1", "type": "genericNode", "position": {"x": 0, "y": 0}}
        node["data"] = {"id": "Agent-1", "type": "Agent", "node": {**agent, "template": template}}
        flow_id = uuid4()
        async with session_scope() as session:
            data = {"nodes": [node], "edges": []}
            session.add(Flow(id=flow_id, name=f"catalog-agent-{flow_id}", data=data, user_id=created_api_key.user_id))
        flow_ids.append(flow_id)
        return str(flow_id)

    yield save
    async with session_scope() as session:
        for flow_id in flow_ids:
            if flow := await session.get(Flow, flow_id):
                await session.delete(flow)
