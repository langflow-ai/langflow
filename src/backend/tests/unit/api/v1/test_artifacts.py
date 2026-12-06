"""``/api/v1/artifacts`` is owner-only: someone else's artifact is a 404, never a 403."""

from uuid import uuid4

import pytest
from httpx import AsyncClient
from langflow.services.auth.utils import get_password_hash
from langflow.services.database.models.artifact.model import PlaygroundArtifactVersion
from langflow.services.database.models.user.model import User
from langflow.services.deps import session_scope
from langflow.services.playground_artifacts.service import create_artifact_revision
from sqlalchemy import func
from sqlmodel import select

OTHER_PASSWORD = "other-password-123"  # noqa: S105


async def _seed_artifact(user_id, **overrides):
    payload = {"key": "report", "title": "Quarterly report", "kind": "markdown", "content": "# hello"}
    payload.update(overrides)
    async with session_scope() as session:
        revision = await create_artifact_revision(session, actor_id=user_id, **payload)
        return {
            "id": str(revision.artifact.id),
            "key": revision.artifact.key,
            "version": revision.version.version,
        }


@pytest.fixture
async def other_user_headers(client: AsyncClient):
    username = f"artifact-other-{uuid4().hex[:8]}"
    async with session_scope() as session:
        user = User(
            username=username,
            password=get_password_hash(OTHER_PASSWORD),
            is_active=True,
            is_superuser=False,
        )
        session.add(user)
        await session.flush()
        user_id = user.id
    response = await client.post("api/v1/login", data={"username": username, "password": OTHER_PASSWORD})
    assert response.status_code == 200
    return user_id, {"Authorization": f"Bearer {response.json()['access_token']}"}


async def test_should_list_nothing_for_a_user_without_artifacts(client: AsyncClient, logged_in_headers):
    response = await client.get("api/v1/artifacts", headers=logged_in_headers)

    assert response.status_code == 200, response.text
    assert response.json() == {"artifacts": [], "total": 0, "page": 1, "limit": 50, "total_pages": 0}


async def test_should_list_the_callers_artifacts_newest_update_first(
    client: AsyncClient, logged_in_headers, active_user
):
    await _seed_artifact(active_user.id, key="first", title="First")
    await _seed_artifact(active_user.id, key="second", title="Second")

    response = await client.get("api/v1/artifacts", headers=logged_in_headers)

    body = response.json()
    assert response.status_code == 200, response.text
    assert body["total"] == 2
    assert [artifact["key"] for artifact in body["artifacts"]] == ["second", "first"]
    assert body["artifacts"][0]["latest_version"] == 1
    assert "content" not in body["artifacts"][0]


async def test_should_page_the_list_and_report_the_unpaged_total(client: AsyncClient, logged_in_headers, active_user):
    await _seed_artifact(active_user.id, key="first", title="First")
    await _seed_artifact(active_user.id, key="second", title="Second")

    response = await client.get("api/v1/artifacts?limit=1&offset=1", headers=logged_in_headers)

    body = response.json()
    assert len(body["artifacts"]) == 1
    assert body == {**body, "total": 2, "page": 2, "limit": 1, "total_pages": 2}


async def test_should_filter_the_list_by_search_kind_and_flow(client: AsyncClient, logged_in_headers, active_user):
    await _seed_artifact(active_user.id, key="chart", title="Revenue chart", kind="svg", content="<svg/>")
    await _seed_artifact(active_user.id, key="notes", title="Meeting notes")

    by_search = await client.get("api/v1/artifacts?search=revenue", headers=logged_in_headers)
    by_kind = await client.get("api/v1/artifacts?kind=markdown", headers=logged_in_headers)
    by_flow = await client.get(f"api/v1/artifacts?flow_id={uuid4()}", headers=logged_in_headers)

    assert [artifact["key"] for artifact in by_search.json()["artifacts"]] == ["chart"]
    assert [artifact["key"] for artifact in by_kind.json()["artifacts"]] == ["notes"]
    assert by_flow.json() == {"artifacts": [], "total": 0, "page": 1, "limit": 50, "total_pages": 0}


async def test_should_refuse_an_unsupported_kind_filter(client: AsyncClient, logged_in_headers):
    response = await client.get("api/v1/artifacts?kind=pdf", headers=logged_in_headers)

    assert response.status_code == 422, response.text
    assert "Kind 'pdf' isn't supported" in response.json()["detail"]


async def test_should_refuse_a_page_size_over_the_cap(client: AsyncClient, logged_in_headers):
    response = await client.get("api/v1/artifacts?limit=500", headers=logged_in_headers)

    assert response.status_code == 422, response.text


async def test_should_read_metadata_with_the_version_list_and_no_content(
    client: AsyncClient, logged_in_headers, active_user
):
    seeded = await _seed_artifact(active_user.id)
    await _seed_artifact(active_user.id, content="# hello again")

    response = await client.get(f"api/v1/artifacts/{seeded['id']}", headers=logged_in_headers)

    body = response.json()
    assert response.status_code == 200, response.text
    assert body["latest_version"] == 2
    assert [version["version"] for version in body["versions"]] == [2, 1]
    assert body["versions"][0]["size_bytes"] == len(b"# hello again")
    assert all("content" not in version for version in body["versions"])


async def test_should_read_one_versions_content(client: AsyncClient, logged_in_headers, active_user):
    seeded = await _seed_artifact(active_user.id)
    await _seed_artifact(active_user.id, content="# hello again")

    first = await client.get(f"api/v1/artifacts/{seeded['id']}/versions/1", headers=logged_in_headers)
    second = await client.get(f"api/v1/artifacts/{seeded['id']}/versions/2", headers=logged_in_headers)

    assert first.json()["content"] == "# hello"
    assert second.json()["content"] == "# hello again"
    assert second.json()["kind"] == "markdown"
    assert second.json()["title"] == "Quarterly report"


async def test_should_answer_404_for_a_version_that_does_not_exist(client: AsyncClient, logged_in_headers, active_user):
    seeded = await _seed_artifact(active_user.id)

    response = await client.get(f"api/v1/artifacts/{seeded['id']}/versions/9", headers=logged_in_headers)

    assert response.status_code == 404, response.text
    assert response.json()["detail"] == "Artifact version not found"


async def test_should_refuse_version_zero(client: AsyncClient, logged_in_headers, active_user):
    seeded = await _seed_artifact(active_user.id)

    response = await client.get(f"api/v1/artifacts/{seeded['id']}/versions/0", headers=logged_in_headers)

    assert response.status_code == 422, response.text


async def test_should_answer_404_for_an_unknown_artifact(client: AsyncClient, logged_in_headers):
    response = await client.get(f"api/v1/artifacts/{uuid4()}", headers=logged_in_headers)

    assert response.status_code == 404, response.text
    assert response.json()["detail"] == "Artifact not found"


async def test_should_rename_an_artifact(client: AsyncClient, logged_in_headers, active_user):
    seeded = await _seed_artifact(active_user.id)

    response = await client.patch(
        f"api/v1/artifacts/{seeded['id']}", json={"title": "Renamed"}, headers=logged_in_headers
    )

    assert response.status_code == 200, response.text
    assert response.json()["title"] == "Renamed"
    assert response.json()["latest_version"] == 1


async def test_should_refuse_an_empty_title(client: AsyncClient, logged_in_headers, active_user):
    seeded = await _seed_artifact(active_user.id)

    response = await client.patch(f"api/v1/artifacts/{seeded['id']}", json={"title": "   "}, headers=logged_in_headers)

    assert response.status_code == 400, response.text
    assert response.json()["detail"] == "Artifact title must not be empty."


async def test_should_delete_an_artifact_with_all_of_its_versions(client: AsyncClient, logged_in_headers, active_user):
    seeded = await _seed_artifact(active_user.id)
    await _seed_artifact(active_user.id, content="# hello again")

    response = await client.delete(f"api/v1/artifacts/{seeded['id']}", headers=logged_in_headers)

    assert response.status_code == 204, response.text
    assert (await client.get(f"api/v1/artifacts/{seeded['id']}", headers=logged_in_headers)).status_code == 404
    async with session_scope() as session:
        remaining = (await session.exec(select(func.count()).select_from(PlaygroundArtifactVersion))).one()
    assert remaining == 0


@pytest.mark.parametrize("method", ["get", "patch", "delete"])
async def test_should_answer_404_for_another_users_artifact(
    client: AsyncClient, logged_in_headers, other_user_headers, method
):
    other_user_id, _ = other_user_headers
    seeded = await _seed_artifact(other_user_id)

    response = await client.request(
        method.upper(),
        f"api/v1/artifacts/{seeded['id']}",
        json={"title": "Stolen"} if method == "patch" else None,
        headers=logged_in_headers,
    )

    assert response.status_code == 404, response.text
    assert response.json()["detail"] == "Artifact not found"


async def test_should_hide_another_users_version_content(client: AsyncClient, logged_in_headers, other_user_headers):
    other_user_id, _ = other_user_headers
    seeded = await _seed_artifact(other_user_id)

    response = await client.get(f"api/v1/artifacts/{seeded['id']}/versions/1", headers=logged_in_headers)

    assert response.status_code == 404, response.text
    assert response.json()["detail"] == "Artifact not found"


async def test_should_keep_each_owners_list_separate(
    client: AsyncClient, logged_in_headers, other_user_headers, active_user
):
    other_user_id, other_headers = other_user_headers
    await _seed_artifact(other_user_id, key="theirs", title="Theirs")
    await _seed_artifact(active_user.id, key="mine", title="Mine")

    mine = await client.get("api/v1/artifacts", headers=logged_in_headers)
    theirs = await client.get("api/v1/artifacts", headers=other_headers)

    assert [artifact["key"] for artifact in mine.json()["artifacts"]] == ["mine"]
    assert [artifact["key"] for artifact in theirs.json()["artifacts"]] == ["theirs"]


async def test_should_require_authentication(client: AsyncClient):
    response = await client.get("api/v1/artifacts")

    # The platform's credential-less answer, same as every other v1 router.
    assert response.status_code == 403, response.text
    assert response.json()["detail"] == "No authentication credentials provided"


async def test_artifact_routes_stay_in_the_openapi_schema(client: AsyncClient):
    schema = (await client.get("openapi.json")).json()

    assert "/api/v1/artifacts/{artifact_id}" in schema["paths"]
    assert schema["paths"]["/api/v1/artifacts/{artifact_id}"]["get"]["tags"] == ["Artifacts"]
