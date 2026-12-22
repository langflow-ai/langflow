"""A new user gets a random ``session_version``, so a token forged without the claim never passes for them."""

from datetime import timedelta
from uuid import UUID, uuid4

from httpx import AsyncClient
from langflow.services.database.models.user.model import User, UserCreate
from langflow.services.deps import get_auth_service, session_scope
from sqlmodel import select

PASSWORD = "session-version-password"  # noqa: S105  # pragma: allowlist secret


def test_new_user_rows_get_distinct_random_session_versions():
    built = User(username="built", password="hashed")  # noqa: S106 - fixture hash
    signed_up = User.model_validate(UserCreate(username="signed-up", password=PASSWORD), from_attributes=True)

    versions = [built.session_version, signed_up.session_version]
    assert all(isinstance(version, str) and 32 <= len(version) <= 64 for version in versions)
    assert len(set(versions)) == 2


async def _stored_session_version(user_id: UUID) -> str | None:
    async with session_scope() as session:
        return (await session.get(User, user_id)).session_version


async def test_user_created_through_signup_has_a_session_version(client: AsyncClient):
    response = await client.post("api/v1/users/", json={"username": f"signup-{uuid4().hex[:8]}", "password": PASSWORD})

    assert response.status_code == 201, response.text
    assert "session_version" not in response.json()
    assert await _stored_session_version(UUID(response.json()["id"])) is not None


async def test_superuser_created_at_setup_has_a_session_version(client: AsyncClient):  # noqa: ARG001
    async with session_scope() as session:
        user = await get_auth_service().create_super_user(f"admin-{uuid4().hex[:8]}", PASSWORD, session)
        user_id = user.id

    assert await _stored_session_version(user_id) is not None


async def test_token_forged_without_session_version_is_rejected_for_a_new_user(client: AsyncClient, active_user):
    """No ``sign-out-all`` is needed: the new row already holds a value the forged token lacks."""
    forged = get_auth_service().create_token({"sub": str(active_user.id), "type": "access"}, timedelta(minutes=5))

    response = await client.get("api/v1/users/whoami", headers={"Authorization": f"Bearer {forged}"})

    assert response.status_code == 401


async def test_new_user_can_log_in_refresh_and_read_whoami(client: AsyncClient):
    username = f"fresh-{uuid4().hex[:8]}"
    assert (await client.post("api/v1/users/", json={"username": username, "password": PASSWORD})).status_code == 201
    async with session_scope() as session:
        # Signup may leave the account inactive until an administrator approves it.
        user = (await session.exec(select(User).where(User.username == username))).one()
        user.is_active = True
        session.add(user)

    client.cookies.clear()
    login = await client.post("api/v1/login", data={"username": username, "password": PASSWORD})
    assert login.status_code == 200, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    assert (await client.get("api/v1/users/whoami", headers=headers)).status_code == 200

    refreshed = await client.post("api/v1/refresh")
    assert refreshed.status_code == 200, refreshed.text
    headers = {"Authorization": f"Bearer {refreshed.json()['access_token']}"}
    whoami = await client.get("api/v1/users/whoami", headers=headers)
    assert whoami.status_code == 200
    assert whoami.json()["username"] == username
    assert "session_version" not in whoami.json()
