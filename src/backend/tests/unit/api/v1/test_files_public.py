"""A shareable-playground visitor can attach a file without signing in.

The flow upload route requires the flow's owner, so a visitor on a deployment
with login required was refused, and the playground then logged them out.
``/api/v1/files/public/upload/{flow_id}`` accepts an attachment for a flow
anyone may run, under the same direct-link grant as the public run.
"""

from __future__ import annotations

import re
import time
from uuid import uuid4

import pytest
from httpx import AsyncClient, codes
from langflow.services.database.models.message.model import MessageTable
from lfx.services.deps import session_scope
from lfx.utils.file_path_security import flow_storage_scope
from sqlmodel import select

UPLOAD_ROUTE = "api/v1/files/public/upload/{}"


def _as_visitor(client: AsyncClient, client_id: str = "attaching-visitor") -> None:
    client.cookies.clear()
    client.cookies.set("client_id", client_id)


async def _upload(client: AsyncClient, flow_id, name: str = "notes.txt", content: bytes = b"visitor notes"):
    return await client.post(UPLOAD_ROUTE.format(flow_id), files={"file": (name, content, "text/plain")})


@pytest.fixture
async def flow_id(client: AsyncClient, json_memory_chatbot_no_llm, logged_in_headers):
    from tests.unit.build_utils import create_flow

    return await create_flow(client, json_memory_chatbot_no_llm, logged_in_headers)


@pytest.fixture
async def public_flow_id(client: AsyncClient, flow_id, logged_in_headers):
    response = await client.patch(f"api/v1/flows/{flow_id}", json={"access_type": "PUBLIC"}, headers=logged_in_headers)
    assert response.status_code == codes.OK
    return flow_id


@pytest.fixture
def public_upload_limit_mb(monkeypatch):
    from langflow.services.deps import get_settings_service

    settings = get_settings_service().settings
    monkeypatch.setattr(settings, "public_max_file_size_upload", 1)
    return 1


@pytest.mark.security
async def test_a_signed_out_visitor_attaches_a_file_and_sends_it(client: AsyncClient, public_flow_id):
    _as_visitor(client)

    response = await _upload(client, public_flow_id)

    assert response.status_code == codes.CREATED, response.text
    file_path = response.json()["file_path"]
    assert file_path.startswith(f"{flow_storage_scope(public_flow_id)}/"), file_path
    assert file_path.endswith("_notes.txt"), file_path

    async with client.stream(
        "POST",
        "api/v2/workflows/public",
        json={"flow_id": str(public_flow_id), "input_value": "see my notes", "files": [file_path]},
    ) as run:
        body = "".join([chunk async for chunk in run.aiter_text()])
    assert run.status_code == codes.OK, body
    async with session_scope() as session:
        messages = (await session.exec(select(MessageTable).where(MessageTable.text == "see my notes"))).all()
    stored = [str(path).replace("\\", "/") for message in messages for path in message.files or []]
    assert len(stored) == 1, stored
    assert stored[0].endswith(file_path), stored


@pytest.mark.security
async def test_another_visitor_cannot_guess_an_attachments_path(client: AsyncClient, public_flow_id):
    _as_visitor(client)

    first = (await _upload(client, public_flow_id)).json()["file_path"]
    second = (await _upload(client, public_flow_id)).json()["file_path"]

    # The same name uploaded in the same second must not land on one predictable key.
    assert first != second
    assert re.search(r"_[0-9a-f]{32}_notes\.txt$", first), first


@pytest.mark.security
async def test_a_private_or_unknown_flow_refuses_the_upload_the_same_way(client: AsyncClient, flow_id):
    _as_visitor(client)

    private = await _upload(client, flow_id)
    unknown = await _upload(client, uuid4())

    assert private.status_code == codes.NOT_FOUND
    assert private.content == unknown.content


@pytest.mark.security
async def test_a_file_over_the_public_limit_is_refused(client: AsyncClient, public_flow_id, public_upload_limit_mb):
    _as_visitor(client)

    response = await _upload(client, public_flow_id, content=b"x" * (public_upload_limit_mb * 1024 * 1024 + 1))

    assert response.status_code == codes.REQUEST_ENTITY_TOO_LARGE, response.text
    assert f"{public_upload_limit_mb}MB" in response.json()["detail"]


@pytest.mark.security
async def test_a_body_far_over_the_limit_is_cut_off_while_it_streams(
    client: AsyncClient, public_flow_id, public_upload_limit_mb
):
    _as_visitor(client)

    response = await _upload(client, public_flow_id, content=b"x" * (public_upload_limit_mb * 1024 * 1024 * 3))

    assert response.status_code == codes.REQUEST_ENTITY_TOO_LARGE, response.text


@pytest.mark.security
async def test_the_owners_upload_limit_is_unchanged(
    client: AsyncClient, public_flow_id, logged_in_headers, public_upload_limit_mb
):
    response = await client.post(
        f"api/v1/files/upload/{public_flow_id}",
        files={"file": ("notes.txt", b"x" * (public_upload_limit_mb * 1024 * 1024 + 1), "text/plain")},
        headers=logged_in_headers,
    )

    assert response.status_code == codes.CREATED, response.text


@pytest.mark.security
@pytest.mark.parametrize("name", ["setup.exe", "notes", "archive.zip"])
async def test_only_chat_attachment_types_are_accepted(client: AsyncClient, public_flow_id, name):
    _as_visitor(client)

    response = await _upload(client, public_flow_id, name=name)

    assert response.status_code == codes.UNSUPPORTED_MEDIA_TYPE, response.text


async def test_a_file_name_too_long_to_store_is_refused_not_failed(client: AsyncClient, public_flow_id):
    """The stored name adds a 53-byte prefix, and a file name holds at most 255 bytes on disk."""
    _as_visitor(client)

    longest = await _upload(client, public_flow_id, name="a" * 198 + ".txt")
    too_long = await _upload(client, public_flow_id, name="a" * 199 + ".txt")
    too_long_in_bytes = await _upload(client, public_flow_id, name="é" * 100 + ".txt")

    assert longest.status_code == codes.CREATED, longest.text
    assert too_long.status_code == codes.BAD_REQUEST, too_long.text
    assert "too long" in too_long.json()["detail"]
    assert too_long_in_bytes.status_code == codes.BAD_REQUEST, too_long_in_bytes.text


@pytest.mark.security
@pytest.mark.parametrize("name", ["../notes.txt", "nested/notes.txt", "..\\notes.txt"])
async def test_a_file_name_with_a_path_is_refused(client: AsyncClient, public_flow_id, name):
    _as_visitor(client)

    response = await _upload(client, public_flow_id, name=name)

    assert response.status_code == codes.BAD_REQUEST, response.text


@pytest.mark.security
async def test_a_visitors_upload_is_removed_once_it_expires_and_the_owners_stays(
    client: AsyncClient, public_flow_id, logged_in_headers
):
    from datetime import datetime, timedelta, timezone

    from langflow.services.deps import get_settings_service, get_storage_service
    from langflow.services.task.temp_flow_cleanup import cleanup_expired_visitor_uploads

    owner = await client.post(
        f"api/v1/files/upload/{public_flow_id}",
        files={"file": ("owner.txt", b"owner notes", "text/plain")},
        headers=logged_in_headers,
    )
    assert owner.status_code == codes.CREATED, owner.text
    _as_visitor(client)
    visitor = await _upload(client, public_flow_id)
    assert visitor.status_code == codes.CREATED, visitor.text
    folder = flow_storage_scope(public_flow_id)
    owner_name = owner.json()["file_path"].removeprefix(f"{folder}/")
    visitor_name = visitor.json()["file_path"].removeprefix(f"{folder}/")
    storage = get_storage_service()

    await cleanup_expired_visitor_uploads()
    assert {owner_name, visitor_name} <= set(await storage.list_files(folder))

    expiration = get_settings_service().settings.public_flow_expiration
    await cleanup_expired_visitor_uploads(now=datetime.now(timezone.utc) + timedelta(seconds=expiration + 60))

    remaining = set(await storage.list_files(folder))
    assert visitor_name not in remaining
    assert owner_name in remaining


@pytest.fixture
def server_time_zone(monkeypatch):
    if not hasattr(time, "tzset"):
        pytest.skip("Switching the process time zone needs time.tzset")

    def switch(zone: str) -> None:
        monkeypatch.setenv("TZ", zone)
        time.tzset()

    yield switch
    monkeypatch.undo()
    time.tzset()


@pytest.mark.security
async def test_a_visitors_upload_expires_on_time_when_the_sweeping_server_is_in_another_time_zone(
    client: AsyncClient, public_flow_id, server_time_zone
):
    from datetime import datetime, timedelta, timezone

    from langflow.services.deps import get_settings_service, get_storage_service
    from langflow.services.task.temp_flow_cleanup import cleanup_expired_visitor_uploads

    # Replicas of one deployment can run in different time zones: this one stores, another sweeps.
    server_time_zone("UTC-14")
    uploaded_at = datetime.now(timezone.utc)
    _as_visitor(client)
    visitor = await _upload(client, public_flow_id)
    assert visitor.status_code == codes.CREATED, visitor.text
    folder = flow_storage_scope(public_flow_id)
    visitor_name = visitor.json()["file_path"].removeprefix(f"{folder}/")
    server_time_zone("UTC+10")
    expiration = timedelta(seconds=get_settings_service().settings.public_flow_expiration)
    storage = get_storage_service()

    await cleanup_expired_visitor_uploads(now=uploaded_at + expiration - timedelta(minutes=2))
    assert visitor_name in await storage.list_files(folder)

    await cleanup_expired_visitor_uploads(now=uploaded_at + expiration + timedelta(minutes=2))
    assert visitor_name not in await storage.list_files(folder)


@pytest.fixture
def _fresh_limiter():
    import langflow.services.rate_limit.service as rate_limit_module

    original = rate_limit_module._limiter
    rate_limit_module._limiter = None
    yield
    rate_limit_module._limiter = original


@pytest.mark.security
@pytest.mark.usefixtures("_fresh_limiter")
def test_uploads_are_throttled_per_client_ip(monkeypatch):
    from fastapi.testclient import TestClient
    from langflow.main import create_app
    from langflow.services.deps import get_settings_service

    settings = get_settings_service().settings
    monkeypatch.setattr(settings, "rate_limit_enabled", True)
    monkeypatch.setattr(settings, "public_flow_rate_limit_per_minute", 2)
    # No lifespan here, so the first two fail at the flow lookup; the third must stop before it.
    sync_client = TestClient(create_app(), raise_server_exceptions=False)
    route = UPLOAD_ROUTE.format(uuid4())

    statuses = [
        sync_client.post(route, files={"file": ("notes.txt", b"hi", "text/plain")}).status_code for _ in range(3)
    ]

    assert statuses[2] == codes.TOO_MANY_REQUESTS, statuses
    assert codes.TOO_MANY_REQUESTS not in statuses[:2], statuses


@pytest.mark.parametrize(("public_mb", "max_mb", "effective_mb"), [(10, 1024, 10), (2048, 1024, 1024)])
async def test_the_config_tells_a_visitor_the_limit_the_route_applies(
    client: AsyncClient, monkeypatch, public_mb, max_mb, effective_mb
):
    from langflow.services.deps import get_settings_service

    settings = get_settings_service().settings
    monkeypatch.setattr(settings, "public_max_file_size_upload", public_mb)
    monkeypatch.setattr(settings, "max_file_size_upload", max_mb)
    _as_visitor(client)

    response = await client.get("api/v1/config")

    assert response.status_code == codes.OK
    assert response.json()["public_max_file_size_upload"] == effective_mb
