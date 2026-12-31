from datetime import datetime, timedelta, timezone
from urllib.parse import quote
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient

# Assuming you have these imports available
from langflow.api.v1 import monitor as monitor_api
from langflow.memory import aadd_messagetables
from langflow.schema.validators import str_to_timestamp, timestamp_to_str
from langflow.services.auth.utils import get_auth_service
from langflow.services.database.models.flow.model import Flow
from langflow.services.database.models.message import MessageCreate, MessageRead, MessageUpdate
from langflow.services.database.models.message.model import MessageTable
from langflow.services.database.models.user.model import User, UserRead
from langflow.services.deps import session_scope


@pytest.fixture
async def created_message(active_user):
    async with session_scope() as session:
        # Create a flow for the user so messages can be filtered by user
        flow = Flow(name="test_flow_for_message", user_id=active_user.id, data={"nodes": [], "edges": []})
        session.add(flow)
        await session.flush()

        message = MessageCreate(text="Test message", sender="User", sender_name="User", session_id="session_id")
        messagetable = MessageTable.model_validate(message, from_attributes=True)
        messagetable.flow_id = flow.id
        messagetables = await aadd_messagetables([messagetable], session)
        return MessageRead.model_validate(messagetables[0], from_attributes=True)


@pytest.fixture
async def other_active_user(client):  # noqa: ARG001
    username = f"other-user-{uuid4().hex[:8]}"
    async with session_scope() as session:
        user = User(
            username=username,
            password=get_auth_service().get_password_hash("testpassword"),
            is_active=True,
            is_superuser=False,
        )
        session.add(user)
        await session.flush()
        await session.refresh(user)
        user = UserRead.model_validate(user, from_attributes=True)

    yield user

    async with session_scope() as session:
        db_user = await session.get(User, user.id)
        if db_user:
            await session.delete(db_user)


@pytest.fixture
async def other_logged_in_headers(client: AsyncClient, other_active_user):
    login_data = {"username": other_active_user.username, "password": "testpassword"}
    response = await client.post("api/v1/login", data=login_data)
    assert response.status_code == 200
    tokens = response.json()
    return {"Authorization": f"Bearer {tokens['access_token']}"}


@pytest.fixture
async def cross_user_messages(active_user, other_active_user):
    async with session_scope() as session:
        active_flow = Flow(
            name=f"active-flow-{uuid4().hex[:8]}", user_id=active_user.id, data={"nodes": [], "edges": []}
        )
        other_flow = Flow(
            name=f"other-flow-{uuid4().hex[:8]}",
            user_id=other_active_user.id,
            data={"nodes": [], "edges": []},
        )
        session.add(active_flow)
        session.add(other_flow)
        await session.flush()

        owned_message = MessageTable.model_validate(
            MessageCreate(text="Owned message", sender="User", sender_name="User", session_id="owned-session"),
            from_attributes=True,
        )
        owned_message.flow_id = active_flow.id

        foreign_message = MessageTable.model_validate(
            MessageCreate(text="Foreign message", sender="User", sender_name="User", session_id="foreign-session"),
            from_attributes=True,
        )
        foreign_message.flow_id = other_flow.id

        created_messages = await aadd_messagetables([owned_message, foreign_message], session)
        return {
            "owned_message": created_messages[0],
            "foreign_message": created_messages[1],
            "foreign_session_id": "foreign-session",
        }


@pytest.fixture
async def created_messages(session, active_user):  # noqa: ARG001
    async with session_scope() as _session:
        # Create a flow for the user so messages can be filtered by user
        flow = Flow(name="test_flow_for_messages", user_id=active_user.id, data={"nodes": [], "edges": []})
        _session.add(flow)
        await _session.flush()

        messages = [
            MessageCreate(text="Test message 1", sender="User", sender_name="User", session_id="session_id2"),
            MessageCreate(text="Test message 2", sender="User", sender_name="User", session_id="session_id2"),
            MessageCreate(text="Test message 3", sender="AI", sender_name="AI", session_id="session_id2"),
        ]
        messagetables = [MessageTable.model_validate(message, from_attributes=True) for message in messages]
        for mt in messagetables:
            mt.flow_id = flow.id
        return await aadd_messagetables(messagetables, _session)


@pytest.fixture
async def timestamped_messages(active_user):
    async with session_scope() as session:
        flow = Flow(name="test_flow_for_message_ordering", user_id=active_user.id, data={"nodes": [], "edges": []})
        session.add(flow)
        await session.flush()

        base_timestamp = datetime(2026, 1, 1, tzinfo=timezone.utc)
        messages = [
            MessageCreate(
                text=f"Message {index}",
                sender="User",
                sender_name="User",
                session_id="ordered-session",
                timestamp=base_timestamp + timedelta(minutes=index),
            )
            for index in range(3)
        ]
        messagetables = [MessageTable.model_validate(message, from_attributes=True) for message in messages]
        for message in messagetables:
            message.flow_id = flow.id
        return await aadd_messagetables(messagetables, session)


@pytest.fixture
async def created_messages_multiple_sessions(session, active_user):  # noqa: ARG001
    """Create messages across multiple distinct sessions for bulk-delete testing."""
    async with session_scope() as _session:
        flow = Flow(name="test_flow_for_bulk_delete", user_id=active_user.id, data={"nodes": [], "edges": []})
        _session.add(flow)
        await _session.flush()

        messages = [
            MessageCreate(text="Session A msg 1", sender="User", sender_name="User", session_id="bulk_session_a"),
            MessageCreate(text="Session A msg 2", sender="AI", sender_name="AI", session_id="bulk_session_a"),
            MessageCreate(text="Session B msg 1", sender="User", sender_name="User", session_id="bulk_session_b"),
            MessageCreate(text="Session B msg 2", sender="AI", sender_name="AI", session_id="bulk_session_b"),
            MessageCreate(text="Session C msg 1", sender="User", sender_name="User", session_id="bulk_session_c"),
        ]
        messagetables = [MessageTable.model_validate(message, from_attributes=True) for message in messages]
        for mt in messagetables:
            mt.flow_id = flow.id
        return await aadd_messagetables(messagetables, _session)


@pytest.fixture
async def messages_with_datetime_session_id(session, active_user):  # noqa: ARG001
    """Create messages with datetime-like session IDs that contain characters requiring URL encoding."""
    datetime_session_id = "2024-01-15 10:30:45 UTC"  # Contains spaces and colons
    async with session_scope() as _session:
        # Create a flow for the user so messages can be filtered by user
        flow = Flow(name="test_flow_for_datetime_messages", user_id=active_user.id, data={"nodes": [], "edges": []})
        _session.add(flow)
        await _session.flush()

        messages = [
            MessageCreate(text="Datetime message 1", sender="User", sender_name="User", session_id=datetime_session_id),
            MessageCreate(text="Datetime message 2", sender="AI", sender_name="AI", session_id=datetime_session_id),
        ]
        messagetables = [MessageTable.model_validate(message, from_attributes=True) for message in messages]
        for mt in messagetables:
            mt.flow_id = flow.id
        created_messages = await aadd_messagetables(messagetables, _session)
        return created_messages, datetime_session_id


@pytest.mark.api_key_required
async def test_delete_messages(client: AsyncClient, created_messages, logged_in_headers):
    response = await client.request(
        "DELETE", "api/v1/monitor/messages", json=[str(msg.id) for msg in created_messages], headers=logged_in_headers
    )
    assert response.status_code == 204, response.text
    assert response.reason_phrase == "No Content"


@pytest.mark.api_key_required
async def test_get_messages_does_not_return_other_users_messages(
    client: AsyncClient, logged_in_headers, other_logged_in_headers, cross_user_messages
):
    response = await client.get("api/v1/monitor/messages", headers=logged_in_headers)
    assert response.status_code == 200, response.text
    returned_ids = {message["id"] for message in response.json()}
    assert str(cross_user_messages["owned_message"].id) in returned_ids
    assert str(cross_user_messages["foreign_message"].id) not in returned_ids

    other_response = await client.get("api/v1/monitor/messages", headers=other_logged_in_headers)
    assert other_response.status_code == 200, other_response.text
    other_returned_ids = {message["id"] for message in other_response.json()}
    assert str(cross_user_messages["foreign_message"].id) in other_returned_ids
    assert str(cross_user_messages["owned_message"].id) not in other_returned_ids


@pytest.mark.usefixtures("timestamped_messages")
async def test_get_messages_defaults_to_timestamp_ascending(client: AsyncClient, logged_in_headers):
    response = await client.get(
        "api/v1/monitor/messages",
        headers=logged_in_headers,
        params={"session_id": "ordered-session"},
    )

    assert response.status_code == 200, response.text
    assert [message["text"] for message in response.json()] == ["Message 0", "Message 1", "Message 2"]


@pytest.mark.usefixtures("timestamped_messages")
async def test_get_messages_supports_descending_order_with_pagination(client: AsyncClient, logged_in_headers):
    response = await client.get(
        "api/v1/monitor/messages",
        headers=logged_in_headers,
        params={"session_id": "ordered-session", "order": "DESC", "limit": 2, "offset": 1},
    )

    assert response.status_code == 200, response.text
    assert [message["text"] for message in response.json()] == ["Message 1", "Message 0"]


@pytest.mark.usefixtures("timestamped_messages")
async def test_get_messages_rejects_invalid_order_direction(client: AsyncClient, logged_in_headers):
    response = await client.get(
        "api/v1/monitor/messages",
        headers=logged_in_headers,
        params={"session_id": "ordered-session", "order": "sideways"},
    )

    assert response.status_code == 400, response.text
    assert response.json()["detail"] == "Invalid order direction: sideways"


@pytest.mark.api_key_required
async def test_update_message(client: AsyncClient, logged_in_headers, created_message):
    message_id = created_message.id
    message_update = MessageUpdate(text="Updated content")
    response = await client.put(
        f"api/v1/monitor/messages/{message_id}", json=message_update.model_dump(), headers=logged_in_headers
    )
    assert response.status_code == 200, response.text
    updated_message = MessageRead(**response.json())
    assert updated_message.text == "Updated content"


async def test_update_message_cannot_overwrite_server_session_source(
    client: AsyncClient, logged_in_headers, created_message
):
    async with session_scope() as session:
        db_message = await session.get(MessageTable, created_message.id)
        assert db_message is not None
        db_message.session_metadata = {"source": "api", "tenant": "original"}
        session.add(db_message)

    response = await client.put(
        f"api/v1/monitor/messages/{created_message.id}",
        json={"session_metadata": {"source": "playground", "tenant": "edited"}},
        headers=logged_in_headers,
    )

    assert response.status_code == 200, response.text
    assert response.json()["session_metadata"] == {"source": "api", "tenant": "edited"}


async def test_update_message_syncs_langfuse_feedback(
    client: AsyncClient, logged_in_headers, created_message, monkeypatch
):
    async with session_scope() as session:
        db_message = await session.get(MessageTable, created_message.id)
        assert db_message is not None
        db_message.run_id = UUID("467ca2ce-4a57-40ce-a911-94ac679d8a79")
        db_message.session_metadata = {"langfuse_trace_id": "81955a84cb1a1a096639ba1612a48ac0"}
        session.add(db_message)
        await session.flush()

    captured = {}

    def fake_sync(**kwargs):
        captured.update(
            {
                "message_id": str(kwargs["message_id"]),
                "trace_id": kwargs["trace_id"],
                "positive_feedback": kwargs["positive_feedback"],
            }
        )

    monkeypatch.setattr(monitor_api, "sync_feedback_score", fake_sync)
    monkeypatch.setattr(monitor_api, "_langfuse_feedback_sync_enabled", lambda: True)

    message_update = MessageUpdate(properties={"positive_feedback": True})
    response = await client.put(
        f"api/v1/monitor/messages/{created_message.id}",
        json=message_update.model_dump(exclude_none=True),
        headers=logged_in_headers,
    )

    assert response.status_code == 200, response.text
    assert captured == {
        "message_id": str(created_message.id),
        "trace_id": "81955a84cb1a1a096639ba1612a48ac0",
        "positive_feedback": True,
    }


async def test_update_message_does_not_sync_langfuse_feedback_without_langfuse_trace_id(
    client: AsyncClient, logged_in_headers, created_message, monkeypatch
):
    async with session_scope() as session:
        db_message = await session.get(MessageTable, created_message.id)
        assert db_message is not None
        db_message.run_id = UUID("467ca2ce-4a57-40ce-a911-94ac679d8a79")
        db_message.session_metadata = {}
        session.add(db_message)
        await session.flush()

    sync_called = False

    def fake_sync(**kwargs):  # noqa: ARG001
        nonlocal sync_called
        sync_called = True

    monkeypatch.setattr(monitor_api, "sync_feedback_score", fake_sync)
    monkeypatch.setattr(monitor_api, "_langfuse_feedback_sync_enabled", lambda: True)

    message_update = MessageUpdate(properties={"positive_feedback": True})
    response = await client.put(
        f"api/v1/monitor/messages/{created_message.id}",
        json=message_update.model_dump(exclude_none=True),
        headers=logged_in_headers,
    )

    assert response.status_code == 200, response.text
    assert sync_called is False


async def test_update_message_does_not_sync_when_langfuse_feedback_disabled(
    client: AsyncClient, logged_in_headers, created_message, monkeypatch
):
    async with session_scope() as session:
        db_message = await session.get(MessageTable, created_message.id)
        assert db_message is not None
        db_message.session_metadata = {"langfuse_trace_id": "81955a84cb1a1a096639ba1612a48ac0"}
        session.add(db_message)
        await session.flush()

    sync_called = False

    def fake_sync(**kwargs):  # noqa: ARG001
        nonlocal sync_called
        sync_called = True

    monkeypatch.setattr(monitor_api, "sync_feedback_score", fake_sync)
    monkeypatch.setattr(monitor_api, "_langfuse_feedback_sync_enabled", lambda: False)

    message_update = MessageUpdate(properties={"positive_feedback": True})
    response = await client.put(
        f"api/v1/monitor/messages/{created_message.id}",
        json=message_update.model_dump(exclude_none=True),
        headers=logged_in_headers,
    )

    assert response.status_code == 200, response.text
    assert sync_called is False


async def test_update_message_deletes_langfuse_feedback_when_cleared(
    client: AsyncClient, logged_in_headers, created_message, monkeypatch
):
    async with session_scope() as session:
        db_message = await session.get(MessageTable, created_message.id)
        assert db_message is not None
        db_message.session_metadata = {"langfuse_trace_id": "81955a84cb1a1a096639ba1612a48ac0"}
        db_message.properties = {"positive_feedback": True}
        session.add(db_message)
        await session.flush()

    delete_calls = []
    sync_called = False

    def fake_delete(**kwargs):
        delete_calls.append(str(kwargs["message_id"]))

    def fake_sync(**kwargs):  # noqa: ARG001
        nonlocal sync_called
        sync_called = True

    monkeypatch.setattr(monitor_api, "delete_feedback_score", fake_delete)
    monkeypatch.setattr(monitor_api, "sync_feedback_score", fake_sync)
    monkeypatch.setattr(monitor_api, "_langfuse_feedback_sync_enabled", lambda: True)

    message_update = MessageUpdate(properties={"positive_feedback": None})
    response = await client.put(
        f"api/v1/monitor/messages/{created_message.id}",
        json=message_update.model_dump(),
        headers=logged_in_headers,
    )

    assert response.status_code == 200, response.text
    assert delete_calls == [str(created_message.id)]
    assert sync_called is False


@pytest.mark.api_key_required
async def test_update_message_not_found(client: AsyncClient, logged_in_headers):
    non_existent_id = UUID("00000000-0000-0000-0000-000000000000")
    message_update = MessageUpdate(text="Updated content")
    response = await client.put(
        f"api/v1/monitor/messages/{non_existent_id}", json=message_update.model_dump(), headers=logged_in_headers
    )
    assert response.status_code == 404, response.text
    assert response.json()["detail"] == "Message not found"


async def test_update_message_returns_404_when_message_is_deleted_during_update(
    client: AsyncClient,
    logged_in_headers,
    created_message,
    monkeypatch,
):
    original_get_message_for_user = monitor_api.get_message_for_user
    deleted_message = False

    async def get_message_then_delete(session, user_id, message_id):
        nonlocal deleted_message
        db_message = await original_get_message_for_user(session, user_id, message_id)
        if db_message is not None and not deleted_message:
            deleted_message = True
            async with session_scope() as deleting_session:
                message_to_delete = await deleting_session.get(MessageTable, message_id)
                assert message_to_delete is not None
                await deleting_session.delete(message_to_delete)
        return db_message

    monkeypatch.setattr(monitor_api, "get_message_for_user", get_message_then_delete)

    response = await client.put(
        f"api/v1/monitor/messages/{created_message.id}",
        json=MessageUpdate(text="Raced update").model_dump(),
        headers=logged_in_headers,
    )

    assert deleted_message is True
    assert response.status_code == 404, response.text
    assert response.json() == {"detail": "Message not found"}


async def test_update_message_sanitizes_unexpected_update_errors(
    client: AsyncClient,
    logged_in_headers,
    created_message,
    monkeypatch,
):
    sensitive_error = (
        f"UPDATE message SET text='secret' WHERE id='{created_message.id}' "  # noqa: S608
        "postgresql://admin:password@database.internal/langflow"  # pragma: allowlist secret
    )

    def fail_update(*_args, **_kwargs):
        raise RuntimeError(sensitive_error)

    monkeypatch.setattr(MessageTable, "sqlmodel_update", fail_update)

    response = await client.put(
        f"api/v1/monitor/messages/{created_message.id}",
        json=MessageUpdate(text="Updated content").model_dump(),
        headers=logged_in_headers,
    )

    assert response.status_code == 500, response.text
    assert response.json() == {"detail": monitor_api.MESSAGE_UPDATE_FAILED}
    assert sensitive_error not in response.text
    assert str(created_message.id) not in response.text


@pytest.mark.api_key_required
async def test_delete_messages_cannot_delete_other_users_messages(
    client: AsyncClient, logged_in_headers, cross_user_messages, other_logged_in_headers
):
    foreign_message_id = str(cross_user_messages["foreign_message"].id)

    response = await client.request(
        "DELETE",
        "api/v1/monitor/messages",
        json=[foreign_message_id],
        headers=logged_in_headers,
    )
    assert response.status_code == 204, response.text

    own_view = await client.get("api/v1/monitor/messages", headers=logged_in_headers)
    assert own_view.status_code == 200, own_view.text
    assert str(cross_user_messages["owned_message"].id) in {message["id"] for message in own_view.json()}

    other_view = await client.get("api/v1/monitor/messages", headers=other_logged_in_headers)
    assert other_view.status_code == 200, other_view.text
    assert foreign_message_id in {message["id"] for message in other_view.json()}


@pytest.mark.api_key_required
async def test_update_message_cannot_update_other_users_message(
    client: AsyncClient, logged_in_headers, cross_user_messages, other_logged_in_headers
):
    foreign_message_id = cross_user_messages["foreign_message"].id
    response = await client.put(
        f"api/v1/monitor/messages/{foreign_message_id}",
        json=MessageUpdate(text="Hijacked").model_dump(),
        headers=logged_in_headers,
    )
    assert response.status_code == 404, response.text
    assert response.json()["detail"] == "Message not found"

    other_view = await client.get("api/v1/monitor/messages", headers=other_logged_in_headers)
    assert other_view.status_code == 200, other_view.text
    foreign_message = next(message for message in other_view.json() if message["id"] == str(foreign_message_id))
    assert foreign_message["text"] == "Foreign message"


@pytest.mark.api_key_required
async def test_delete_messages_session(client: AsyncClient, created_messages, logged_in_headers):
    session_id = "session_id2"
    response = await client.delete(f"api/v1/monitor/messages/session/{session_id}", headers=logged_in_headers)
    assert response.status_code == 204
    assert response.reason_phrase == "No Content"

    assert len(created_messages) == 3
    response = await client.get("api/v1/monitor/messages", headers=logged_in_headers)
    assert response.status_code == 200
    assert len(response.json()) == 0


@pytest.mark.api_key_required
async def test_delete_messages_session_cannot_delete_other_users_messages(
    client: AsyncClient, logged_in_headers, cross_user_messages, other_logged_in_headers
):
    response = await client.delete(
        f"api/v1/monitor/messages/session/{cross_user_messages['foreign_session_id']}",
        headers=logged_in_headers,
    )
    assert response.status_code == 204, response.text

    own_view = await client.get("api/v1/monitor/messages", headers=logged_in_headers)
    assert own_view.status_code == 200, own_view.text
    assert str(cross_user_messages["owned_message"].id) in {message["id"] for message in own_view.json()}

    other_view = await client.get(
        "api/v1/monitor/messages",
        headers=other_logged_in_headers,
        params={"session_id": cross_user_messages["foreign_session_id"]},
    )
    assert other_view.status_code == 200, other_view.text
    assert len(other_view.json()) == 1
    assert other_view.json()[0]["id"] == str(cross_user_messages["foreign_message"].id)


# Successfully update session ID for all messages with the old session ID
@pytest.mark.usefixtures("session")
async def test_successfully_update_session_id(client, logged_in_headers, created_messages):
    old_session_id = "session_id2"
    new_session_id = "new_session_id"

    response = await client.patch(
        f"api/v1/monitor/messages/session/{old_session_id}",
        params={"new_session_id": new_session_id},
        headers=logged_in_headers,
    )

    assert response.status_code == 200, response.text
    updated_messages = response.json()
    assert len(updated_messages) == len(created_messages)
    for message in updated_messages:
        assert message["session_id"] == new_session_id

    response = await client.get(
        "api/v1/monitor/messages", headers=logged_in_headers, params={"session_id": new_session_id}
    )
    assert response.status_code == 200
    assert len(response.json()) == len(created_messages)
    messages = response.json()
    for message in messages:
        assert message["session_id"] == new_session_id
        response_timestamp = message["timestamp"]
        timestamp = str_to_timestamp(response_timestamp)
        timestamp_str = timestamp_to_str(timestamp)
        assert timestamp_str == response_timestamp

    # Messages default to timestamp ASC (oldest first): User, User, AI
    assert messages[0]["sender"] == "User"
    assert messages[1]["sender"] == "User"
    assert messages[2]["sender"] == "AI"


@pytest.mark.api_key_required
async def test_update_session_id_cannot_modify_other_users_messages(
    client: AsyncClient, logged_in_headers, cross_user_messages, other_logged_in_headers
):
    response = await client.patch(
        f"api/v1/monitor/messages/session/{cross_user_messages['foreign_session_id']}",
        params={"new_session_id": "hijacked-session"},
        headers=logged_in_headers,
    )
    assert response.status_code == 404, response.text
    assert response.json()["detail"] == "No messages found with the given session ID"

    other_view = await client.get("api/v1/monitor/messages", headers=other_logged_in_headers)
    assert other_view.status_code == 200, other_view.text
    foreign_message = next(
        message for message in other_view.json() if message["id"] == str(cross_user_messages["foreign_message"].id)
    )
    assert foreign_message["session_id"] == cross_user_messages["foreign_session_id"]


# No messages found with the given session ID
@pytest.mark.usefixtures("session")
async def test_no_messages_found_with_given_session_id(client, logged_in_headers):
    old_session_id = "non_existent_session_id"
    new_session_id = "new_session_id"

    response = await client.patch(
        f"/messages/session/{old_session_id}", params={"new_session_id": new_session_id}, headers=logged_in_headers
    )

    assert response.status_code == 404, response.text
    assert response.json()["detail"] == "Not Found"


# Test for URL-encoded datetime session ID
@pytest.mark.api_key_required
async def test_get_messages_with_url_encoded_datetime_session_id(
    client: AsyncClient, messages_with_datetime_session_id, logged_in_headers
):
    """Test that URL-encoded datetime session IDs are properly decoded and matched."""
    _created_messages, datetime_session_id = messages_with_datetime_session_id

    # URL encode the datetime session ID (spaces become %20, colons become %3A)
    encoded_session_id = quote(datetime_session_id)

    # Test with URL-encoded session ID
    response = await client.get(
        "api/v1/monitor/messages", params={"session_id": encoded_session_id}, headers=logged_in_headers
    )

    assert response.status_code == 200, response.text
    messages = response.json()
    assert len(messages) == 2

    # Verify all messages have the correct (decoded) session ID
    for message in messages:
        assert message["session_id"] == datetime_session_id

    # Verify message content
    assert messages[0]["text"] == "Datetime message 1"
    assert messages[1]["text"] == "Datetime message 2"


@pytest.mark.api_key_required
async def test_get_messages_with_non_encoded_datetime_session_id(
    client: AsyncClient, messages_with_datetime_session_id, logged_in_headers
):
    """Test that non-URL-encoded datetime session IDs also work correctly."""
    _created_messages, datetime_session_id = messages_with_datetime_session_id

    # Test with non-encoded session ID (should still work due to unquote being safe for non-encoded strings)
    response = await client.get(
        "api/v1/monitor/messages", params={"session_id": datetime_session_id}, headers=logged_in_headers
    )

    assert response.status_code == 200, response.text
    messages = response.json()
    assert len(messages) == 2

    # Verify all messages have the correct session ID
    for message in messages:
        assert message["session_id"] == datetime_session_id


@pytest.mark.api_key_required
async def test_get_messages_with_various_encoded_characters(client: AsyncClient, logged_in_headers, active_user):
    """Test various URL-encoded characters in session IDs."""
    # Create a session ID with various special characters
    special_session_id = "test+session:2024@domain.com"

    async with session_scope() as session:
        # Create a flow for the user so messages can be filtered by user
        flow = Flow(name="test_flow_for_special_chars", user_id=active_user.id, data={"nodes": [], "edges": []})
        session.add(flow)
        await session.flush()

        message = MessageCreate(
            text="Special chars message", sender="User", sender_name="User", session_id=special_session_id
        )
        messagetable = MessageTable.model_validate(message, from_attributes=True)
        messagetable.flow_id = flow.id
        await aadd_messagetables([messagetable], session)

    # URL encode the session ID
    encoded_session_id = quote(special_session_id)

    # Test with URL-encoded session ID
    response = await client.get(
        "api/v1/monitor/messages", params={"session_id": encoded_session_id}, headers=logged_in_headers
    )

    assert response.status_code == 200, response.text
    messages = response.json()
    assert len(messages) == 1
    assert messages[0]["session_id"] == special_session_id
    assert messages[0]["text"] == "Special chars message"


@pytest.mark.api_key_required
async def test_get_messages_empty_result_with_encoded_nonexistent_session(client: AsyncClient, logged_in_headers):
    """Test that URL-encoded non-existent session IDs return empty results."""
    nonexistent_session_id = "2024-12-31 23:59:59 UTC"
    encoded_session_id = quote(nonexistent_session_id)

    response = await client.get(
        "api/v1/monitor/messages", params={"session_id": encoded_session_id}, headers=logged_in_headers
    )

    assert response.status_code == 200, response.text
    messages = response.json()
    assert len(messages) == 0


# ── Bulk delete sessions ──────────────────────────────────────────────────────


@pytest.mark.api_key_required
async def test_delete_messages_sessions_bulk(
    client: AsyncClient,
    created_messages_multiple_sessions,  # noqa: ARG001
    logged_in_headers,
):
    """Bulk-delete messages for multiple sessions in a single request."""
    session_ids = ["bulk_session_a", "bulk_session_b"]
    response = await client.request(
        "DELETE",
        "api/v1/monitor/messages/sessions",
        json=session_ids,
        headers=logged_in_headers,
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["deleted_count"] == 2
    assert "Messages deleted successfully" in data["message"]

    # Verify that messages for the deleted sessions are gone
    for sid in session_ids:
        response = await client.get("api/v1/monitor/messages", params={"session_id": sid}, headers=logged_in_headers)
        assert response.status_code == 200
        assert response.json() == [], f"Expected no messages for session {sid!r}"

    # Verify that messages for the untouched session are still present
    response = await client.get(
        "api/v1/monitor/messages", params={"session_id": "bulk_session_c"}, headers=logged_in_headers
    )
    assert response.status_code == 200
    assert len(response.json()) == 1


@pytest.mark.api_key_required
async def test_delete_messages_sessions_all(
    client: AsyncClient,
    created_messages_multiple_sessions,  # noqa: ARG001
    logged_in_headers,
):
    """Bulk-delete messages for ALL sessions at once."""
    session_ids = ["bulk_session_a", "bulk_session_b", "bulk_session_c"]
    response = await client.request(
        "DELETE",
        "api/v1/monitor/messages/sessions",
        json=session_ids,
        headers=logged_in_headers,
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["deleted_count"] == 3

    # All messages should be gone
    response = await client.get("api/v1/monitor/messages", headers=logged_in_headers)
    assert response.status_code == 200
    assert response.json() == []


@pytest.mark.api_key_required
async def test_delete_messages_sessions_empty_list(client: AsyncClient, logged_in_headers):
    """Bulk-delete with an empty list should succeed without error."""
    response = await client.request(
        "DELETE",
        "api/v1/monitor/messages/sessions",
        json=[],
        headers=logged_in_headers,
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["deleted_count"] == 0
    assert "No sessions to delete" in data["message"]


@pytest.mark.api_key_required
async def test_delete_messages_sessions_nonexistent(client: AsyncClient, logged_in_headers):
    """Bulk-delete with session IDs that don't exist should succeed (no-op) and return 0 deleted."""
    response = await client.request(
        "DELETE",
        "api/v1/monitor/messages/sessions",
        json=["nonexistent_session_1", "nonexistent_session_2"],
        headers=logged_in_headers,
    )
    assert response.status_code == 200, response.text
    data = response.json()
    # Should return 0 since no sessions actually had messages deleted
    assert data["deleted_count"] == 0


@pytest.mark.api_key_required
async def test_delete_messages_sessions_partial_match(
    client: AsyncClient,
    created_messages_multiple_sessions,  # noqa: ARG001
    logged_in_headers,
):
    """Bulk-delete where some session IDs exist and some don't — only existing ones are removed."""
    session_ids = ["bulk_session_a", "does_not_exist"]
    response = await client.request(
        "DELETE",
        "api/v1/monitor/messages/sessions",
        json=session_ids,
        headers=logged_in_headers,
    )
    assert response.status_code == 200, response.text
    data = response.json()
    # Should return 1 since only bulk_session_a actually had messages deleted
    assert data["deleted_count"] == 1


@pytest.mark.api_key_required
async def test_delete_messages_sessions_exceeds_limit(client: AsyncClient, logged_in_headers):
    """Bulk-delete with more than 500 session IDs should return 400 error and not delete anything."""
    # Create a list of 501 session IDs
    session_ids = [f"session_{i}" for i in range(501)]
    response = await client.request(
        "DELETE",
        "api/v1/monitor/messages/sessions",
        json=session_ids,
        headers=logged_in_headers,
    )
    assert response.status_code == 400, response.text
    data = response.json()
    assert "Cannot delete more than 500 sessions" in data["detail"]
    # After a 400 error, no deletions should have occurred


@pytest.fixture
async def many_timestamped_messages(active_user):
    """Create enough messages to exercise the default/clamped history window (issue #15023)."""
    async with session_scope() as session:
        flow = Flow(name="test_flow_for_message_pagination", user_id=active_user.id, data={"nodes": [], "edges": []})
        session.add(flow)
        await session.flush()

        base_timestamp = datetime(2026, 1, 1, tzinfo=timezone.utc)
        messages = [
            MessageCreate(
                text=f"Pagination message {index}",
                sender="User",
                # Zero-padded so sender_name order matches timestamp order.
                sender_name=f"Sender {index:03d}",
                session_id="paginated-session",
                timestamp=base_timestamp + timedelta(minutes=index),
            )
            for index in range(250)
        ]
        messagetables = [MessageTable.model_validate(message, from_attributes=True) for message in messages]
        for message in messagetables:
            message.flow_id = flow.id
        return await aadd_messagetables(messagetables, session)


# ── Session lists are bounded and newest-activity first (issue #15463) ─────────

_SESSIONS_URL = "api/v1/monitor/messages/sessions"
_SESSION_BASE_TIME = datetime(2026, 1, 1, tzinfo=timezone.utc)


async def _add_session_messages(flow_id: UUID, sessions: dict[str, list[int]]) -> None:
    """Bulk-insert one message per (session, minute offset) pair."""
    async with session_scope() as session:
        session.add_all(
            MessageTable(
                text="m",
                sender="User",
                sender_name="User",
                session_id=session_id,
                flow_id=flow_id,
                category="message",
                files=[],
                properties={},
                content_blocks=[],
                timestamp=_SESSION_BASE_TIME + timedelta(minutes=minute),
            )
            for session_id, minutes in sessions.items()
            for minute in minutes
        )


@pytest.fixture
async def session_flow_id(active_user):
    async with session_scope() as session:
        flow = Flow(name=f"session-list-{uuid4().hex[:8]}", user_id=active_user.id, data={"nodes": [], "edges": []})
        session.add(flow)
        await session.flush()
        return flow.id


@pytest.fixture
async def many_sessions(session_flow_id):
    """250 sessions where a higher index means a more recent latest message."""
    await _add_session_messages(session_flow_id, {f"s-{i:03d}": [i] for i in range(250)})
    return [f"s-{i:03d}" for i in reversed(range(250))]


# The flow-scoped and the all-flows listings share one query shape and must behave alike.
_session_scopes = pytest.mark.parametrize("scoped", [True, False], ids=["flow_id", "no_flow_id"])


def _scope_params(*, scoped: bool, flow_id: UUID) -> dict[str, str]:
    return {"flow_id": str(flow_id)} if scoped else {}


@_session_scopes
@pytest.mark.parametrize(
    ("limit", "expected_count"),
    [(None, monitor_api._MESSAGES_DEFAULT_LIMIT), (0, monitor_api._MESSAGES_DEFAULT_LIMIT), (7, 7), (1000, 200)],
)
async def test_get_sessions_is_bounded(
    client: AsyncClient, logged_in_headers, session_flow_id, many_sessions, scoped, limit, expected_count
):
    params = _scope_params(scoped=scoped, flow_id=session_flow_id) | ({} if limit is None else {"limit": limit})
    response = await client.get(_SESSIONS_URL, params=params, headers=logged_in_headers)

    assert response.status_code == 200, response.text
    assert response.json() == many_sessions[:expected_count]


@_session_scopes
async def test_get_sessions_pages_cover_every_session_once(
    client: AsyncClient, logged_in_headers, session_flow_id, many_sessions, scoped
):
    pages = []
    for offset in range(0, 300, 100):
        response = await client.get(
            _SESSIONS_URL,
            params=_scope_params(scoped=scoped, flow_id=session_flow_id) | {"limit": 100, "offset": offset},
            headers=logged_in_headers,
        )
        assert response.status_code == 200, response.text
        pages.append(response.json())

    assert [len(page) for page in pages] == [100, 100, 50]
    assert [session_id for page in pages for session_id in page] == many_sessions


@_session_scopes
async def test_get_sessions_orders_by_latest_message_with_session_id_tie_break(
    client: AsyncClient, logged_in_headers, session_flow_id, scoped
):
    await _add_session_messages(
        session_flow_id,
        {
            # Oldest first message, but the most recent latest message.
            "old-start-new-end": [0, 50],
            "middle": [20],
            # Same latest timestamp: the greater session_id comes first.
            "tie-a": [30],
            "tie-b": [10, 30],
        },
    )
    response = await client.get(
        _SESSIONS_URL, params=_scope_params(scoped=scoped, flow_id=session_flow_id), headers=logged_in_headers
    )

    assert response.status_code == 200, response.text
    assert response.json() == ["old-start-new-end", "tie-b", "tie-a", "middle"]


@_session_scopes
async def test_get_sessions_excludes_agentic_without_consuming_the_limit(
    client: AsyncClient, logged_in_headers, session_flow_id, scoped
):
    await _add_session_messages(
        session_flow_id,
        {"agentic_1": [90], "agentic_2": [91], "real-1": [1], "real-2": [2], "real-3": [3]},
    )
    response = await client.get(
        _SESSIONS_URL,
        params=_scope_params(scoped=scoped, flow_id=session_flow_id) | {"limit": 2},
        headers=logged_in_headers,
    )

    assert response.status_code == 200, response.text
    assert response.json() == ["real-3", "real-2"]


@_session_scopes
async def test_get_sessions_does_not_leak_other_flows_or_users(
    client: AsyncClient,
    logged_in_headers,
    session_flow_id,
    active_user,
    scoped,
    cross_user_messages,  # noqa: ARG001
):
    async with session_scope() as session:
        sibling = Flow(name=f"sibling-{uuid4().hex[:8]}", user_id=active_user.id, data={"nodes": [], "edges": []})
        session.add(sibling)
        await session.flush()
        sibling_id = sibling.id
    await _add_session_messages(session_flow_id, {"mine": [1]})
    await _add_session_messages(sibling_id, {"sibling": [2]})

    response = await client.get(
        _SESSIONS_URL, params=_scope_params(scoped=scoped, flow_id=session_flow_id), headers=logged_in_headers
    )

    assert response.status_code == 200, response.text
    sessions = response.json()
    assert "foreign-session" not in sessions
    # The all-flows listing legitimately includes the user's other flows; the flow-scoped one must not.
    assert ("sibling" in sessions) is (not scoped)
    assert "mine" in sessions


@pytest.mark.parametrize("params", [{"limit": -1}, {"offset": -1}])
async def test_get_sessions_rejects_negative_paging(client: AsyncClient, logged_in_headers, params):
    response = await client.get(_SESSIONS_URL, params=params, headers=logged_in_headers)

    assert response.status_code == 422


@pytest.fixture
async def shared_virtual_flow_messages(active_user):
    """Create messages under the authenticated virtual flow id used by /messages/shared (issue #15023)."""
    async with session_scope() as session:
        from langflow.api.utils.flow_utils import compute_virtual_flow_id

        source_flow_id = uuid4()
        virtual_flow_id = compute_virtual_flow_id(active_user.id, source_flow_id, principal_type="user")
        base_timestamp = datetime(2026, 1, 1, tzinfo=timezone.utc)
        messages = [
            MessageCreate(
                text=f"Shared message {index}",
                sender="User",
                sender_name="User",
                session_id="shared-session",
                timestamp=base_timestamp + timedelta(minutes=index),
            )
            for index in range(250)
        ]
        messagetables = [MessageTable.model_validate(message, from_attributes=True) for message in messages]
        for message in messagetables:
            message.flow_id = virtual_flow_id
        await aadd_messagetables(messagetables, session)
        return source_flow_id


@pytest.mark.usefixtures("many_timestamped_messages")
async def test_get_messages_defaults_to_bounded_recent_window(client: AsyncClient, logged_in_headers):
    """Without a limit the endpoint must return only the newest default-limit window (issue #15023)."""
    response = await client.get(
        "api/v1/monitor/messages",
        headers=logged_in_headers,
        params={"session_id": "paginated-session"},
    )

    assert response.status_code == 200, response.text
    messages = response.json()
    assert len(messages) == monitor_api._MESSAGES_DEFAULT_LIMIT
    # The newest window is returned chronologically (ascending).
    assert messages[0]["text"] == "Pagination message 150"
    assert messages[-1]["text"] == "Pagination message 249"


@pytest.mark.usefixtures("many_timestamped_messages")
async def test_get_messages_clamps_limit_to_server_side_maximum(client: AsyncClient, logged_in_headers):
    """A client-requested limit above the server maximum is clamped, not honored (issue #15023)."""
    response = await client.get(
        "api/v1/monitor/messages",
        headers=logged_in_headers,
        params={"session_id": "paginated-session", "limit": 100000},
    )

    assert response.status_code == 200, response.text
    messages = response.json()
    assert len(messages) == monitor_api._MESSAGES_MAX_LIMIT
    assert messages[0]["text"] == "Pagination message 50"
    assert messages[-1]["text"] == "Pagination message 249"


@pytest.mark.usefixtures("many_timestamped_messages")
async def test_get_messages_offset_pages_through_older_messages(client: AsyncClient, logged_in_headers):
    """Offset skips the most recent rows so callers can page through older history (issue #15023)."""
    response = await client.get(
        "api/v1/monitor/messages",
        headers=logged_in_headers,
        params={"session_id": "paginated-session", "limit": 100, "offset": 100},
    )

    assert response.status_code == 200, response.text
    messages = response.json()
    assert len(messages) == 100
    assert messages[0]["text"] == "Pagination message 50"
    assert messages[-1]["text"] == "Pagination message 149"


@pytest.mark.usefixtures("many_timestamped_messages")
async def test_get_messages_non_timestamp_order_by_pages_newest_window_by_timestamp(
    client: AsyncClient, logged_in_headers
):
    """A non-timestamp order_by must still select the newest window by timestamp (issue #15023).

    The fixture's sender_name is zero-padded and monotonic with timestamp, so
    sorting by sender_name under the old (order-by-then-paginate) behavior would
    have returned the alphabetically-first (i.e. oldest) rows instead of the
    newest window.
    """
    # Newest 100 rows by timestamp, displayed in sender_name order.
    first_page = await client.get(
        "api/v1/monitor/messages",
        headers=logged_in_headers,
        params={"session_id": "paginated-session", "order_by": "sender_name", "limit": 100},
    )

    assert first_page.status_code == 200, first_page.text
    assert [message["text"] for message in first_page.json()] == [
        f"Pagination message {index}" for index in range(150, 250)
    ]

    # offset=100 pages to the next-older window: every returned row has an older
    # timestamp than every row on the first page (index 50..149 < 150..249).
    second_page = await client.get(
        "api/v1/monitor/messages",
        headers=logged_in_headers,
        params={"session_id": "paginated-session", "order_by": "sender_name", "limit": 100, "offset": 100},
    )

    assert second_page.status_code == 200, second_page.text
    assert [message["text"] for message in second_page.json()] == [
        f"Pagination message {index}" for index in range(50, 150)
    ]


@pytest.mark.usefixtures("shared_virtual_flow_messages")
async def test_get_shared_messages_defaults_to_bounded_recent_window(
    client: AsyncClient, logged_in_headers, shared_virtual_flow_messages
):
    """The shared-flow history endpoint must also bound the default window (issue #15023)."""
    response = await client.get(
        "api/v1/monitor/messages/shared",
        headers=logged_in_headers,
        params={"source_flow_id": str(shared_virtual_flow_messages)},
    )

    assert response.status_code == 200, response.text
    messages = response.json()
    assert len(messages) == monitor_api._MESSAGES_DEFAULT_LIMIT
    assert messages[0]["text"] == "Shared message 150"
    assert messages[-1]["text"] == "Shared message 249"
    # The test validates the error response only


@pytest.fixture
async def many_sessions_messages(active_user):
    """Create 250 messages across 250 distinct sessions to exercise session-list bounding (issue #15463)."""
    async with session_scope() as session:
        flow = Flow(name="test_flow_for_session_pagination", user_id=active_user.id, data={"nodes": [], "edges": []})
        session.add(flow)
        await session.flush()

        base_timestamp = datetime(2026, 1, 1, tzinfo=timezone.utc)
        messages = [
            MessageCreate(
                text=f"Session message {index}",
                sender="User",
                sender_name="User",
                session_id=f"session-{index:03d}",
                timestamp=base_timestamp + timedelta(minutes=index),
            )
            for index in range(250)
        ]
        messagetables = [MessageTable.model_validate(message, from_attributes=True) for message in messages]
        for message in messagetables:
            message.flow_id = flow.id
        return await aadd_messagetables(messagetables, session)


@pytest.mark.parametrize("with_flow_id", [True, False])
async def test_get_message_sessions_defaults_to_bounded_recent_sessions(
    client: AsyncClient, logged_in_headers, many_sessions_messages, with_flow_id
):
    """Without a limit the session list is capped to the newest default-limit sessions (issue #15463)."""
    flow_id = str(many_sessions_messages[0].flow_id)
    response = await client.get(
        "api/v1/monitor/messages/sessions",
        headers=logged_in_headers,
        params={"flow_id": flow_id} if with_flow_id else {},
    )

    assert response.status_code == 200, response.text
    sessions = response.json()
    assert len(sessions) == monitor_api._MESSAGES_DEFAULT_LIMIT
    # Most recent sessions first.
    assert sessions[0] == "session-249"
    assert sessions[-1] == "session-150"


@pytest.mark.parametrize("with_flow_id", [True, False])
async def test_get_message_sessions_clamps_limit_to_server_side_maximum(
    client: AsyncClient, logged_in_headers, many_sessions_messages, with_flow_id
):
    """A client-requested limit above the server maximum is clamped (issue #15463)."""
    flow_id = str(many_sessions_messages[0].flow_id)
    response = await client.get(
        "api/v1/monitor/messages/sessions",
        headers=logged_in_headers,
        params={"flow_id": flow_id, "limit": 100000} if with_flow_id else {"limit": 100000},
    )

    assert response.status_code == 200, response.text
    sessions = response.json()
    assert len(sessions) == monitor_api._MESSAGES_MAX_LIMIT
    assert sessions[0] == "session-249"
    assert sessions[-1] == "session-050"


@pytest.fixture
async def many_shared_sessions_messages(active_user):
    """Create 250 messages across 250 distinct sessions under the shared virtual flow id (issue #15463)."""
    async with session_scope() as session:
        from langflow.api.utils.flow_utils import compute_virtual_flow_id

        source_flow_id = uuid4()
        virtual_flow_id = compute_virtual_flow_id(active_user.id, source_flow_id, principal_type="user")
        base_timestamp = datetime(2026, 1, 1, tzinfo=timezone.utc)
        messages = [
            MessageCreate(
                text=f"Shared session message {index}",
                sender="User",
                sender_name="User",
                session_id=f"session-{index:03d}",
                timestamp=base_timestamp + timedelta(minutes=index),
            )
            for index in range(250)
        ]
        messagetables = [MessageTable.model_validate(message, from_attributes=True) for message in messages]
        for message in messagetables:
            message.flow_id = virtual_flow_id
        await aadd_messagetables(messagetables, session)
        return source_flow_id


@pytest.mark.usefixtures("many_shared_sessions_messages")
async def test_get_shared_message_sessions_defaults_to_bounded_recent_sessions(
    client: AsyncClient, logged_in_headers, many_shared_sessions_messages
):
    """Without a limit the shared session list is capped to the newest default-limit sessions (issue #15463)."""
    response = await client.get(
        "api/v1/monitor/messages/shared/sessions",
        headers=logged_in_headers,
        params={"source_flow_id": str(many_shared_sessions_messages)},
    )

    assert response.status_code == 200, response.text
    sessions = response.json()
    assert len(sessions) == monitor_api._MESSAGES_DEFAULT_LIMIT
    # Most recent sessions first.
    assert sessions[0] == "session-249"
    assert sessions[-1] == "session-150"


@pytest.mark.usefixtures("many_shared_sessions_messages")
async def test_get_shared_message_sessions_clamps_limit_to_server_side_maximum(
    client: AsyncClient, logged_in_headers, many_shared_sessions_messages
):
    """A client-requested limit above the server maximum is clamped for the shared session list (issue #15463)."""
    response = await client.get(
        "api/v1/monitor/messages/shared/sessions",
        headers=logged_in_headers,
        params={"source_flow_id": str(many_shared_sessions_messages), "limit": 100000},
    )

    assert response.status_code == 200, response.text
    sessions = response.json()
    assert len(sessions) == monitor_api._MESSAGES_MAX_LIMIT
    assert sessions[0] == "session-249"
    assert sessions[-1] == "session-050"


@pytest.mark.usefixtures("many_shared_sessions_messages")
async def test_get_shared_message_sessions_respects_explicit_limit_below_default(
    client: AsyncClient, logged_in_headers, many_shared_sessions_messages
):
    """An explicit limit below the default returns exactly that many newest sessions (issue #15463)."""
    response = await client.get(
        "api/v1/monitor/messages/shared/sessions",
        headers=logged_in_headers,
        params={"source_flow_id": str(many_shared_sessions_messages), "limit": 10},
    )

    assert response.status_code == 200, response.text
    sessions = response.json()
    assert len(sessions) == 10
    assert sessions[0] == "session-249"
    assert sessions[-1] == "session-240"


@pytest.fixture
async def shared_sessions_tied_timestamps(active_user):
    """Create 3 distinct sessions whose latest messages share one timestamp (issue #15463)."""
    async with session_scope() as session:
        from langflow.api.utils.flow_utils import compute_virtual_flow_id

        source_flow_id = uuid4()
        virtual_flow_id = compute_virtual_flow_id(active_user.id, source_flow_id, principal_type="user")
        same_timestamp = datetime(2026, 1, 1, tzinfo=timezone.utc)
        messages = [
            MessageCreate(
                text=f"Tied session message {session_id}",
                sender="User",
                sender_name="User",
                session_id=session_id,
                timestamp=same_timestamp,
            )
            for session_id in ("s-a", "s-b", "s-c")
        ]
        messagetables = [MessageTable.model_validate(message, from_attributes=True) for message in messages]
        for message in messagetables:
            message.flow_id = virtual_flow_id
        await aadd_messagetables(messagetables, session)
        return source_flow_id


@pytest.mark.usefixtures("shared_sessions_tied_timestamps")
async def test_get_shared_message_sessions_deterministic_tie_break_ordering(
    client: AsyncClient, logged_in_headers, shared_sessions_tied_timestamps
):
    """Sessions whose latest messages share a timestamp are ordered deterministically by session_id (issue #15463)."""
    response = await client.get(
        "api/v1/monitor/messages/shared/sessions",
        headers=logged_in_headers,
        params={"source_flow_id": str(shared_sessions_tied_timestamps)},
    )

    assert response.status_code == 200, response.text
    assert response.json() == ["s-c", "s-b", "s-a"]


@pytest.mark.parametrize("shared", [False, True])
@pytest.mark.parametrize(("limit", "expected_status"), [(0, 200), (-1, 422)])
async def test_session_list_limit_validation(
    client: AsyncClient,
    logged_in_headers,
    many_sessions_messages,
    many_shared_sessions_messages,
    shared,
    limit,
    expected_status,
):
    if shared:
        endpoint = "api/v1/monitor/messages/shared/sessions"
        params = {"source_flow_id": str(many_shared_sessions_messages), "limit": limit}
    else:
        endpoint = "api/v1/monitor/messages/sessions"
        params = {"flow_id": str(many_sessions_messages[0].flow_id), "limit": limit}

    response = await client.get(endpoint, headers=logged_in_headers, params=params)

    assert response.status_code == expected_status, response.text
    if expected_status == 200:
        assert response.json() == [f"session-{index:03d}" for index in range(249, 149, -1)]


async def test_bulk_session_list_excludes_other_users_sessions(
    client: AsyncClient, logged_in_headers, cross_user_messages
):
    response = await client.get("api/v1/monitor/messages/sessions", headers=logged_in_headers)

    assert response.status_code == 200, response.text
    assert response.json() == ["owned-session"]
    assert cross_user_messages["foreign_session_id"] not in response.json()


@pytest.mark.parametrize("shared", [False, True])
async def test_session_list_orders_by_latest_message_activity(
    client: AsyncClient,
    logged_in_headers,
    many_sessions_messages,
    many_shared_sessions_messages,
    active_user,
    shared,
):
    if shared:
        endpoint = "api/v1/monitor/messages/shared/sessions"
        source_flow_id = many_shared_sessions_messages
        flow_id = monitor_api._compute_shared_message_flow_id(active_user.id, source_flow_id)
        params = {"source_flow_id": str(source_flow_id), "limit": 2}
    else:
        endpoint = "api/v1/monitor/messages/sessions"
        flow_id = many_sessions_messages[0].flow_id
        params = {"flow_id": str(flow_id), "limit": 2}
    async with session_scope() as session:
        message = MessageTable.model_validate(
            MessageCreate(
                text="New activity in an old session",
                sender="User",
                sender_name="User",
                session_id="session-000",
                timestamp=datetime(2026, 1, 2, tzinfo=timezone.utc),
            ),
            from_attributes=True,
        )
        message.flow_id = flow_id
        await aadd_messagetables([message], session)

    response = await client.get(endpoint, headers=logged_in_headers, params=params)

    assert response.status_code == 200, response.text
    assert response.json() == ["session-000", "session-249"]
