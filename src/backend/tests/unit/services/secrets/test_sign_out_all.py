"""``sign_out_all`` ends every native session at once, and leaves API keys alone."""

import os
from datetime import timedelta

from langflow.services.database.models.user.model import User
from langflow.services.deps import get_auth_service, session_scope
from langflow.services.secrets.sessions import sign_out_all
from sqlalchemy import create_engine, text


def _engine():
    return create_engine(os.environ["LANGFLOW_DATABASE_URL"], hide_parameters=True)


def _sign_out_all() -> int:
    engine = _engine()
    try:
        return sign_out_all(engine)
    finally:
        engine.dispose()


def test_sign_out_all_sets_distinct_session_versions(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'users.db'}")
    with engine.begin() as conn:
        conn.execute(text('CREATE TABLE "user" (id TEXT PRIMARY KEY, session_version VARCHAR(64))'))
        conn.execute(text("INSERT INTO \"user\" VALUES ('a', NULL), ('b', 'old'), ('c', NULL)"))

    assert sign_out_all(engine) == 3

    with engine.connect() as conn:
        versions = [row[0] for row in conn.execute(text('SELECT session_version FROM "user"'))]
    engine.dispose()
    assert len(set(versions)) == 3
    assert all(version and version != "old" and len(version) <= 64 for version in versions)


async def test_existing_token_rejected_after_sign_out_all(client, active_user):
    login = await client.post(
        "api/v1/login",
        data={"username": active_user.username, "password": "testpassword"},  # pragma: allowlist secret
    )
    assert login.status_code == 200
    tokens = login.json()
    headers = {"Authorization": f"Bearer {tokens['access_token']}"}
    client.cookies.set("refresh_token_lf", tokens["refresh_token"])
    assert (await client.get("api/v1/users/whoami", headers=headers)).status_code == 200
    # Positive control: a refresh works before sign-out. It issues a replacement token, which we keep.
    refreshed = await client.post("api/v1/refresh")
    assert refreshed.status_code == 200
    replacement = refreshed.json()["refresh_token"]

    assert _sign_out_all() >= 1

    assert (await client.get("api/v1/users/whoami", headers=headers)).status_code == 401
    for refresh_token in (tokens["refresh_token"], replacement):
        client.cookies.set("refresh_token_lf", refresh_token)
        assert (await client.post("api/v1/refresh")).status_code == 401


async def test_token_forged_without_session_version_rejected_after_sign_out_all(client, active_user):
    # A user created before new users got a session version still holds NULL, so the forged token matches it.
    async with session_scope() as session:
        legacy = await session.get(User, active_user.id)
        legacy.session_version = None
        session.add(legacy)
    forged = get_auth_service().create_token({"sub": str(active_user.id), "type": "access"}, timedelta(minutes=5))
    headers = {"Authorization": f"Bearer {forged}"}
    assert (await client.get("api/v1/users/whoami", headers=headers)).status_code == 200

    _sign_out_all()

    assert (await client.get("api/v1/users/whoami", headers=headers)).status_code == 401


async def test_api_key_still_works_after_sign_out_all(client, created_api_key, simple_api_test):
    headers = {"x-api-key": created_api_key.api_key}
    url = f"/api/v1/run/{simple_api_test['id']}"
    assert (await client.post(url, headers=headers)).status_code == 200

    _sign_out_all()

    assert (await client.post(url, headers=headers)).status_code == 200
