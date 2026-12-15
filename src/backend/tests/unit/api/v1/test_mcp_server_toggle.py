"""``mcp_server_enabled=False`` must close every MCP server transport, not only the alias.

The unversioned ``/api/mcp`` alias is mounted at app creation only when the flag is on. The
versioned routers are assembled at import time, so they carry a per-request guard instead:
with the server off, the SSE, message, and Streamable HTTP endpoints (global and per project)
answer 404 before any project lookup or authentication, and the lifespan does not start the
session managers that back them. The project settings routes the UI calls are not transports
and keep working.
"""

from uuid import uuid4

import pytest
from fastapi import HTTPException
from httpx import AsyncClient
from langflow.api.v1 import mcp as mcp_module
from langflow.api.v1 import mcp_projects as mcp_projects_module
from langflow.api.v1.mcp_utils import raise_if_mcp_server_disabled
from langflow.services.database.models.folder import Folder
from lfx.services.deps import get_settings_service, session_scope

GLOBAL_TRANSPORT_REQUESTS = [
    ("HEAD", "api/v1/mcp/sse"),
    ("GET", "api/v1/mcp/sse"),
    ("POST", "api/v1/mcp/"),
    ("HEAD", "api/v1/mcp/streamable"),
    ("GET", "api/v1/mcp/streamable"),
    ("POST", "api/v1/mcp/streamable"),
    ("DELETE", "api/v1/mcp/streamable"),
    ("POST", "api/v1/mcp/streamable/"),
]

PROJECT_TRANSPORT_REQUESTS = [
    ("HEAD", "sse"),
    ("GET", "sse"),
    ("POST", ""),
    ("POST", "/"),
    ("HEAD", "streamable"),
    ("GET", "streamable"),
    ("POST", "streamable"),
    ("DELETE", "streamable"),
    ("POST", "streamable/"),
]


def _project_url(project_id: object, suffix: str) -> str:
    base = f"api/v1/mcp/project/{project_id}"
    return f"{base}{suffix}" if suffix in {"", "/"} else f"{base}/{suffix}"


@pytest.fixture
def mcp_server_disabled(client):  # noqa: ARG001
    """Turn the server off on the running app, after boot, the way a request observes it."""
    settings = get_settings_service().settings
    original = settings.mcp_server_enabled
    settings.mcp_server_enabled = False
    try:
        yield
    finally:
        settings.mcp_server_enabled = original


@pytest.fixture
def boot_with_mcp_server_disabled(monkeypatch):
    """Make the next app boot read the flag as off. Request before ``client``."""
    monkeypatch.setenv("LANGFLOW_MCP_SERVER_ENABLED", "false")
    yield
    # The app fixture leaves its settings service in place; do not leak the override.
    get_settings_service().settings.mcp_server_enabled = True


@pytest.fixture
def started_managers(monkeypatch):
    """Record which MCP session managers the lifespan starts. Request before ``client``."""
    started: list[str] = []
    start_streamable_http_manager = mcp_module.start_streamable_http_manager
    start_project_task_group = mcp_projects_module.start_project_task_group

    async def record_streamable_http(*args, **kwargs):
        started.append("streamable_http")
        await start_streamable_http_manager(*args, **kwargs)

    async def record_project_task_group():
        started.append("project_task_group")
        await start_project_task_group()

    monkeypatch.setattr(mcp_module, "start_streamable_http_manager", record_streamable_http)
    monkeypatch.setattr(mcp_projects_module, "start_project_task_group", record_project_task_group)
    return started


@pytest.fixture
async def existing_project(active_user):
    project_id = uuid4()
    async with session_scope() as session:
        session.add(Folder(id=project_id, name="Server Toggle Project", user_id=active_user.id))
    yield project_id
    async with session_scope() as session:
        project = await session.get(Folder, project_id)
        if project:
            await session.delete(project)


def test_should_allow_transports_when_server_enabled(monkeypatch):
    monkeypatch.setattr(get_settings_service().settings, "mcp_server_enabled", True)

    assert raise_if_mcp_server_disabled() is None


def test_should_reject_transports_with_404_when_server_disabled(monkeypatch):
    """404 with the default detail: a disabled server should look unmounted."""
    monkeypatch.setattr(get_settings_service().settings, "mcp_server_enabled", False)

    with pytest.raises(HTTPException) as exc_info:
        raise_if_mcp_server_disabled()

    assert exc_info.value.status_code == 404
    assert exc_info.value.detail == "Not Found"


def _matching_routes(router, path: str, method: str) -> list:
    routes = [
        route
        for route in router.routes
        if getattr(route, "path", None) == path and method in getattr(route, "methods", set())
    ]
    assert routes, f"route {method} {path} not found"
    return routes


def test_should_guard_every_route_on_the_global_router():
    """The global router holds only transports, so no route on it may skip the guard."""
    assert mcp_module.router.routes
    for route in mcp_module.router.routes:
        assert route.dependant.dependencies[0].call is raise_if_mcp_server_disabled, route.path


@pytest.mark.parametrize(
    ("path", "method"),
    [
        ("/mcp/project/{project_id}/sse", "HEAD"),
        ("/mcp/project/{project_id}/sse", "GET"),
        ("/mcp/project/{project_id}", "POST"),
        ("/mcp/project/{project_id}/", "POST"),
        ("/mcp/project/{project_id}/streamable", "HEAD"),
        ("/mcp/project/{project_id}/streamable", "GET"),
        ("/mcp/project/{project_id}/streamable", "POST"),
        ("/mcp/project/{project_id}/streamable", "DELETE"),
        ("/mcp/project/{project_id}/streamable/", "POST"),
    ],
)
def test_should_guard_every_project_transport_route_first(path, method):
    """The guard runs first, ahead of project lookup and authentication."""
    for route in _matching_routes(mcp_projects_module.router, path, method):
        assert route.dependant.dependencies[0].call is raise_if_mcp_server_disabled


@pytest.mark.parametrize(
    ("path", "method"),
    [
        ("/mcp/project/{project_id}", "GET"),
        ("/mcp/project/{project_id}", "PATCH"),
        ("/mcp/project/{project_id}/install", "POST"),
        ("/mcp/project/{project_id}/composer-url", "GET"),
        ("/mcp/project/{project_id}/installed", "GET"),
    ],
)
def test_should_leave_project_settings_routes_unguarded(path, method):
    """The settings routes the UI calls are plain REST endpoints, not server transports."""
    for route in _matching_routes(mcp_projects_module.router, path, method):
        assert raise_if_mcp_server_disabled not in [dep.call for dep in route.dependant.dependencies]


@pytest.mark.usefixtures("mcp_server_disabled")
@pytest.mark.parametrize(("method", "path"), GLOBAL_TRANSPORT_REQUESTS)
async def test_should_answer_404_on_global_transports_when_server_disabled(
    client: AsyncClient, logged_in_headers, method, path
):
    """Neither an anonymous nor an authenticated caller reaches a disabled transport."""
    anonymous = await client.request(method, path)
    authenticated = await client.request(method, path, headers=logged_in_headers)

    assert anonymous.status_code == 404
    assert authenticated.status_code == 404
    if method != "HEAD":
        assert anonymous.json() == {"detail": "Not Found"}


@pytest.mark.usefixtures("mcp_server_disabled")
@pytest.mark.parametrize(("method", "suffix"), PROJECT_TRANSPORT_REQUESTS)
async def test_should_not_reveal_project_existence_when_server_disabled(
    client: AsyncClient, existing_project, method, suffix
):
    """An anonymous probe gets the same 404 for a real, an unknown, and a malformed project id."""
    responses = [
        await client.request(method, _project_url(project_id, suffix))
        for project_id in (existing_project, uuid4(), "not-a-uuid")
    ]

    assert [response.status_code for response in responses] == [404, 404, 404]
    assert len({response.content for response in responses}) == 1


@pytest.mark.usefixtures("mcp_server_disabled")
async def test_should_keep_project_settings_route_when_server_disabled(
    client: AsyncClient, existing_project, logged_in_headers
):
    response = await client.get(f"api/v1/mcp/project/{existing_project}", headers=logged_in_headers)

    assert response.status_code == 200
    assert "tools" in response.json()


async def test_should_serve_transport_probes_when_server_enabled(client: AsyncClient, existing_project):
    """Default behavior is unchanged: the liveness probes still answer."""
    assert get_settings_service().settings.mcp_server_enabled is True

    for path in (
        "api/v1/mcp/sse",
        "api/v1/mcp/streamable",
        f"api/v1/mcp/project/{existing_project}/sse",
        f"api/v1/mcp/project/{existing_project}/streamable",
    ):
        response = await client.head(path)
        assert response.status_code == 200, path


async def test_should_start_session_managers_when_server_enabled(started_managers, client: AsyncClient):
    assert client is not None
    assert started_managers == ["streamable_http", "project_task_group"]
    assert mcp_module.get_streamable_http_manager() is not None


async def test_should_not_start_session_managers_when_server_disabled(
    boot_with_mcp_server_disabled,  # noqa: ARG001
    started_managers,
    client: AsyncClient,
):
    """A boot with the flag off starts no MCP session manager and serves no transport."""
    assert get_settings_service().settings.mcp_server_enabled is False
    assert started_managers == []

    for method, path in GLOBAL_TRANSPORT_REQUESTS:
        versioned = await client.request(method, path)
        alias = await client.request(method, path.replace("api/v1/mcp", "api/mcp", 1))
        assert versioned.status_code == 404, (method, path)
        assert alias.status_code == 404, (method, path)

    for method, suffix in PROJECT_TRANSPORT_REQUESTS:
        response = await client.request(method, _project_url(uuid4(), suffix))
        assert response.status_code == 404, (method, suffix)
