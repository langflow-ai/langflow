import asyncio
import sys
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException
from httpx import AsyncClient
from langflow.api.utils.mcp.config_utils import (
    MCPServerValidationResult,
    auto_configure_starter_projects_mcp,
    communicate_or_kill,
    get_url_by_os,
    mcp_server_config_uses_current_uvx_constraint,
    project_mcp_server_name_candidates,
    validate_mcp_server_for_project,
)
from langflow.api.v2.mcp import get_server, validate_mcp_server_config
from langflow.services.auth.mcp_encryption import MCP_CONFIG_VALUE_MASK, encrypt_mcp_config
from langflow.services.database.models import MCPServer
from langflow.services.database.models.flow.model import Flow
from langflow.services.database.models.folder.constants import DEFAULT_FOLDER_NAME
from langflow.services.database.models.folder.model import Folder
from langflow.services.database.models.user.model import User
from langflow.services.deps import session_scope
from sqlmodel import select


def _build_server_config(base_url: str, project_id, transport: str):
    """Return URL and server config for a given transport."""
    suffix = "streamable" if transport == "streamable" else "sse"
    url = f"{base_url}/api/v1/mcp/project/{project_id}/{suffix}"
    if transport == "streamable":  # noqa: SIM108
        args = ["mcp-proxy", "--transport", "streamablehttp", url]
    else:
        args = ["mcp-proxy", url]
    return url, {"command": "uvx", "args": args}


@pytest.mark.parametrize(
    ("constraint_args", "server_args", "expected"),
    [
        (["--with", "mcp~=1.28"], ["--with", "mcp~=1.28", "mcp-proxy"], True),
        (["--with", "mcp~=1.28"], ["mcp-proxy"], False),
        (["--with", "mcp~=1.30"], ["--with", "mcp~=1.28", "mcp-proxy"], False),
        ([], ["mcp-proxy"], True),
        ([], ["--with", "mcp~=1.28", "mcp-proxy"], False),
    ],
)
def test_generated_uvx_config_matches_current_sdk_constraint(constraint_args, server_args, expected):
    config = {"command": "uvx", "args": [*server_args, "--transport", "streamablehttp"]}

    with patch(
        "langflow.api.utils.mcp.config_utils.mcp_sdk_constraint_args",
        return_value=constraint_args,
    ):
        assert mcp_server_config_uses_current_uvx_constraint(config, "mcp-proxy") is expected


@pytest.mark.parametrize(
    "config",
    [
        {"command": "npx", "args": ["mcp-proxy"]},
        {"command": "uvx", "args": "mcp-proxy"},
        {"command": "uvx"},
    ],
)
def test_generated_uvx_config_rejects_non_generated_shapes(config):
    assert mcp_server_config_uses_current_uvx_constraint(config, "mcp-proxy") is False


async def _spawn_sleeper(*_args, **kwargs):
    return await asyncio.create_subprocess_exec(sys.executable, "-c", "import time; time.sleep(30)", **kwargs)


@pytest.mark.asyncio
async def test_communicate_or_kill_reaps_process_when_cancelled():
    proc = await _spawn_sleeper(stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)

    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(communicate_or_kill(proc), timeout=0.2)

    assert proc.returncode is not None


@pytest.mark.asyncio
async def test_communicate_or_kill_finishes_reaping_when_cancelled_again():
    proc = await _spawn_sleeper(stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    real_wait = proc.wait
    reaped = []

    async def slow_wait():
        await asyncio.sleep(0.2)
        code = await real_wait()
        reaped.append(code)
        return code

    proc.wait = slow_wait
    task = asyncio.create_task(communicate_or_kill(proc))
    await asyncio.sleep(0.1)
    task.cancel()
    await asyncio.sleep(0.05)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert reaped
    assert proc.returncode is not None


@pytest.mark.asyncio
async def test_get_url_by_os_kills_hostname_process_when_cancelled():
    child = await _spawn_sleeper(stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    spawned = []

    async def fake_exec(*_args, **_kwargs):
        spawned.append(child)
        return child

    wsl_uname = type("Uname", (), {"release": "5.15.153.1-microsoft-standard-WSL2"})()
    with (
        patch("langflow.api.utils.mcp.config_utils.platform.system", return_value="Linux"),
        patch("langflow.api.utils.mcp.config_utils.platform.uname", return_value=wsl_uname),
        patch("langflow.api.utils.mcp.config_utils.create_subprocess_exec", side_effect=fake_exec),
        pytest.raises(asyncio.TimeoutError),
    ):
        await asyncio.wait_for(
            get_url_by_os("localhost", 7860, "http://localhost:7860/api/v1/mcp/project/p1/streamable"),
            timeout=0.2,
        )

    assert len(spawned) == 1
    assert spawned[0].returncode is not None


class TestMCPServerValidationResult:
    """Test the MCPServerValidationResult class and its properties."""

    def test_init_defaults(self):
        """Test initialization with default values."""
        result = MCPServerValidationResult(server_exists=False, project_id_matches=False)
        assert result.server_exists is False
        assert result.project_id_matches is False
        assert result.server_name == ""
        assert result.existing_config is None
        assert result.conflict_message == ""

    def test_init_with_values(self):
        """Test initialization with custom values."""
        config = {"command": "test", "args": ["arg1"]}
        result = MCPServerValidationResult(
            server_exists=True,
            project_id_matches=True,
            server_name="test-server",
            existing_config=config,
            conflict_message="Test conflict",
        )
        assert result.server_exists is True
        assert result.project_id_matches is True
        assert result.server_name == "test-server"
        assert result.existing_config == config
        assert result.conflict_message == "Test conflict"

    def test_has_conflict_property(self):
        """Test the has_conflict property."""
        # No conflict when server doesn't exist
        result = MCPServerValidationResult(server_exists=False, project_id_matches=False)
        assert result.has_conflict is False

        # No conflict when server exists and project matches
        result = MCPServerValidationResult(server_exists=True, project_id_matches=True)
        assert result.has_conflict is False

        # Conflict when server exists but project doesn't match
        result = MCPServerValidationResult(server_exists=True, project_id_matches=False)
        assert result.has_conflict is True

    def test_should_skip_property(self):
        """Test the should_skip property."""
        # Don't skip when server doesn't exist
        result = MCPServerValidationResult(server_exists=False, project_id_matches=False)
        assert result.should_skip is False

        # Don't skip when server exists but project doesn't match
        result = MCPServerValidationResult(server_exists=True, project_id_matches=False)
        assert result.should_skip is False

        # Skip when server exists and project matches
        result = MCPServerValidationResult(server_exists=True, project_id_matches=True)
        assert result.should_skip is True

    def test_should_proceed_property(self):
        """Test the should_proceed property."""
        # Proceed when server doesn't exist
        result = MCPServerValidationResult(server_exists=False, project_id_matches=False)
        assert result.should_proceed is True

        # Don't proceed when server exists but project doesn't match
        result = MCPServerValidationResult(server_exists=True, project_id_matches=False)
        assert result.should_proceed is False

        # Proceed when server exists and project matches
        result = MCPServerValidationResult(server_exists=True, project_id_matches=True)
        assert result.should_proceed is True


@pytest.mark.usefixtures("administrator_user")
class TestValidateMcpServerForProject:
    """Test the validate_mcp_server_for_project function using real API calls."""

    @pytest.fixture
    async def test_project(self, active_user, client: AsyncClient):  # noqa: ARG002
        """Create a test project for testing."""
        project_id = uuid4()
        async with session_scope() as session:
            project = Folder(
                id=project_id,
                name="Test Project",
                user_id=active_user.id,
                description="Test project for MCP validation",
            )
            session.add(project)
            await session.commit()
            await session.refresh(project)
            yield project
            # Cleanup
            await session.delete(project)
            await session.commit()

    @pytest.mark.asyncio
    async def test_validate_server_not_exists(self, active_user, test_project, client: AsyncClient):  # noqa: ARG002
        """Test validation when server doesn't exist."""
        from langflow.services.deps import get_settings_service, get_storage_service

        async with session_scope() as session:
            storage_service = get_storage_service()
            settings_service = get_settings_service()

            result = await validate_mcp_server_for_project(
                test_project.id, test_project.name, active_user, session, storage_service, settings_service
            )

            assert result.server_exists is False
            assert result.project_id_matches is False
            assert result.server_name == "lf-test_project"
            assert result.existing_config is None
            assert result.conflict_message == ""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("operation", "found"), [("create", True), ("delete", True), ("update", False)])
    async def test_validate_finds_a_row_stored_under_an_older_name(
        self, active_user, test_project, created_api_key, client: AsyncClient, operation, found
    ):
        """Registration and deletion adopt the project's row even when its name is stale.

        Non-Latin names used to collapse to ``lf-unnamed``. Without this, startup
        reconciliation would register a second row and deletion would orphan the first.
        A rename keeps deriving from names, so a real rename still moves the row.
        """
        _, server_config = _build_server_config(client.base_url, test_project.id, "streamable")
        response = await client.post(
            "/api/v2/mcp/servers/lf-unnamed", json=server_config, headers={"x-api-key": created_api_key.api_key}
        )
        assert response.status_code == 200

        from langflow.services.deps import get_settings_service, get_storage_service

        async with session_scope() as session:
            result = await validate_mcp_server_for_project(
                test_project.id,
                test_project.name,
                active_user,
                session,
                get_storage_service(),
                get_settings_service(),
                operation=operation,
            )

        if found:
            assert result.server_exists is True
            assert result.project_id_matches is True
            assert result.server_name == "lf-unnamed"
            assert result.existing_config == server_config
        else:
            assert result.server_exists is False
            assert result.server_name == "lf-test_project"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("transport", ["streamable", "sse"])
    async def test_validate_server_exists_project_matches(
        self, active_user, test_project, created_api_key, client: AsyncClient, transport
    ):
        """Test validation when server exists and project ID matches."""
        _, server_config = _build_server_config(client.base_url, test_project.id, transport)

        # Create MCP server via API
        response = await client.post(
            "/api/v2/mcp/servers/lf-test_project", json=server_config, headers={"x-api-key": created_api_key.api_key}
        )
        assert response.status_code == 200

        from langflow.services.deps import get_settings_service, get_storage_service

        async with session_scope() as session:
            storage_service = get_storage_service()
            settings_service = get_settings_service()

            result = await validate_mcp_server_for_project(
                test_project.id, test_project.name, active_user, session, storage_service, settings_service
            )

            assert result.server_exists is True
            assert result.project_id_matches is True
            assert result.server_name == "lf-test_project"
            assert result.existing_config == server_config
            assert result.conflict_message == ""

        # Cleanup - delete the server
        await client.delete("/api/v2/mcp/servers/lf-test_project", headers={"x-api-key": created_api_key.api_key})

    @pytest.mark.asyncio
    @pytest.mark.parametrize("transport", ["streamable", "sse"])
    async def test_validate_server_falls_back_when_base_name_belongs_to_other_project(
        self, active_user, test_project, created_api_key, client: AsyncClient, transport
    ):
        """A base name taken by a different project yields the id-suffixed name instead of a conflict."""
        base_name, fallback_name = project_mcp_server_name_candidates(test_project.id, test_project.name)
        _, other_config = _build_server_config(client.base_url, uuid4(), transport)
        response = await client.post(
            f"/api/v2/mcp/servers/{base_name}", json=other_config, headers={"x-api-key": created_api_key.api_key}
        )
        assert response.status_code == 200

        from langflow.services.deps import get_settings_service, get_storage_service

        async with session_scope() as session:
            result = await validate_mcp_server_for_project(
                test_project.id,
                test_project.name,
                active_user,
                session,
                get_storage_service(),
                get_settings_service(),
                "create",
            )

            assert result.server_exists is False
            assert result.has_conflict is False
            assert result.server_name == fallback_name
            assert result.conflict_message == ""

        await client.delete(f"/api/v2/mcp/servers/{base_name}", headers={"x-api-key": created_api_key.api_key})

    @pytest.mark.asyncio
    @pytest.mark.parametrize("transport", ["streamable", "sse"])
    async def test_validate_server_finds_own_fallback_server_after_base_name_is_freed(
        self, active_user, test_project, created_api_key, client: AsyncClient, transport
    ):
        """A project registered under the fallback name keeps resolving to it once the base name is free."""
        _, fallback_name = project_mcp_server_name_candidates(test_project.id, test_project.name)
        _, own_config = _build_server_config(client.base_url, test_project.id, transport)
        response = await client.post(
            f"/api/v2/mcp/servers/{fallback_name}", json=own_config, headers={"x-api-key": created_api_key.api_key}
        )
        assert response.status_code == 200

        from langflow.services.deps import get_settings_service, get_storage_service

        async with session_scope() as session:
            result = await validate_mcp_server_for_project(
                test_project.id,
                test_project.name,
                active_user,
                session,
                get_storage_service(),
                get_settings_service(),
                "delete",
            )

            assert result.server_exists is True
            assert result.project_id_matches is True
            assert result.server_name == fallback_name

        await client.delete(f"/api/v2/mcp/servers/{fallback_name}", headers={"x-api-key": created_api_key.api_key})

    @pytest.mark.asyncio
    @pytest.mark.parametrize("transport", ["streamable", "sse"])
    async def test_validate_server_conflicts_when_every_candidate_belongs_to_other_projects(
        self, active_user, test_project, created_api_key, client: AsyncClient, transport
    ):
        """Only when every candidate name is taken by a different project is a conflict reported."""
        candidate_names = project_mcp_server_name_candidates(test_project.id, test_project.name)
        base_name = candidate_names[0]
        _, base_config = _build_server_config(client.base_url, uuid4(), transport)
        for candidate_name in candidate_names:
            _, other_config = _build_server_config(client.base_url, uuid4(), transport)
            config = base_config if candidate_name == base_name else other_config
            response = await client.post(
                f"/api/v2/mcp/servers/{candidate_name}", json=config, headers={"x-api-key": created_api_key.api_key}
            )
            assert response.status_code == 200

        from langflow.services.deps import get_settings_service, get_storage_service

        async with session_scope() as session:
            storage_service = get_storage_service()
            settings_service = get_settings_service()
            results = {
                operation: await validate_mcp_server_for_project(
                    test_project.id,
                    test_project.name,
                    active_user,
                    session,
                    storage_service,
                    settings_service,
                    operation,
                )
                for operation in ("create", "update", "delete")
            }

        assert results["create"].server_exists is True
        assert results["create"].project_id_matches is False
        assert results["create"].server_name == base_name
        assert results["create"].existing_config == base_config
        assert str(test_project.id) in results["create"].conflict_message
        assert "Cannot create MCP server" in results["create"].conflict_message
        assert "Cannot update MCP server" in results["update"].conflict_message
        assert "Cannot delete MCP server" in results["delete"].conflict_message

        for candidate_name in candidate_names:
            await client.delete(f"/api/v2/mcp/servers/{candidate_name}", headers={"x-api-key": created_api_key.api_key})

    @pytest.mark.asyncio
    async def test_validate_server_exception_handling(self, active_user, test_project, client: AsyncClient):  # noqa: ARG002
        """Test exception handling during validation."""
        from langflow.services.deps import get_settings_service, get_storage_service

        async with session_scope() as session:
            storage_service = get_storage_service()
            settings_service = get_settings_service()

            # Mock get_server_list to raise an exception
            with patch("langflow.api.utils.mcp.config_utils.get_server_list") as mock_get_server_list:
                mock_get_server_list.side_effect = Exception("Test error")

                result = await validate_mcp_server_for_project(
                    test_project.id, test_project.name, active_user, session, storage_service, settings_service
                )

                # Should return result allowing operation to proceed on validation failure
                assert result.server_exists is False
                assert result.project_id_matches is False
                assert result.server_name == "lf-test_project"
                assert result.existing_config is None
                assert result.conflict_message == ""


class TestAutoConfigureStarterProjectsMcp:
    """Test the auto_configure_starter_projects_mcp function using real API calls."""

    @pytest.fixture
    async def sample_user_with_starter_project(self, client: AsyncClient):  # noqa: ARG002
        """Create a sample user with starter project for testing."""
        user_id = uuid4()
        project_id = uuid4()
        flow_id = uuid4()

        async with session_scope() as session:
            # Create user
            user = User(
                id=user_id,
                username=f"test_starter_user_{user_id}",
                password="hashed_password",  # noqa: S106  # pragma: allowlist secret
                is_superuser=True,
            )
            session.add(user)

            # Create starter folder
            starter_folder = Folder(
                id=project_id, name=DEFAULT_FOLDER_NAME, user_id=user_id, description="My Collection"
            )
            session.add(starter_folder)

            # Create flow in starter folder
            flow = Flow(
                id=flow_id,
                name="Test Starter Flow",
                description="A test starter flow",
                folder_id=project_id,
                user_id=user_id,
                is_component=False,
                mcp_enabled=None,  # Explicitly set to None to bypass default False
                action_name=None,
                action_description=None,
            )
            session.add(flow)

            await session.commit()

        yield user, starter_folder, flow

        # Cleanup
        async with session_scope() as session:
            # Delete flow first (foreign key dependency)
            flow_to_delete = await session.get(Flow, flow_id)
            if flow_to_delete:
                await session.delete(flow_to_delete)

            # Delete folder
            folder_to_delete = await session.get(Folder, project_id)
            if folder_to_delete:
                await session.delete(folder_to_delete)

            # Delete user
            user_to_delete = await session.get(User, user_id)
            if user_to_delete:
                await session.delete(user_to_delete)

            await session.commit()

    @pytest.mark.asyncio
    async def test_auto_configure_disabled(self, client: AsyncClient):  # noqa: ARG002
        """Test auto-configure when add_projects_to_mcp_servers is disabled."""
        async with session_scope() as session:
            from langflow.services.deps import get_settings_service

            settings_service = get_settings_service()
            original_setting = settings_service.settings.add_projects_to_mcp_servers

            try:
                # Temporarily disable the setting
                settings_service.settings.add_projects_to_mcp_servers = False

                # This should return early without doing anything
                await auto_configure_starter_projects_mcp(session)
                # No assertions needed - just ensuring no exceptions are raised

            finally:
                # Restore original setting
                settings_service.settings.add_projects_to_mcp_servers = original_setting

    @pytest.mark.asyncio
    async def test_auto_configure_no_users(self, client: AsyncClient):  # noqa: ARG002
        """Test auto-configure when no users exist."""
        async with session_scope() as session:
            from langflow.services.deps import get_settings_service

            settings_service = get_settings_service()
            original_setting = settings_service.settings.add_projects_to_mcp_servers

            try:
                # Enable the setting
                settings_service.settings.add_projects_to_mcp_servers = True

                # Delete all users for this test
                users = (await session.exec(select(User))).all()
                for user in users:
                    await session.delete(user)
                await session.commit()

                # This should handle empty users list gracefully
                await auto_configure_starter_projects_mcp(session)
                # No assertions needed - just ensuring no exceptions are raised

            finally:
                # Restore original setting
                settings_service.settings.add_projects_to_mcp_servers = original_setting

    @pytest.mark.asyncio
    async def test_auto_configure_success(self, sample_user_with_starter_project, client: AsyncClient):  # noqa: ARG002
        """Test successful auto-configuration of starter projects."""
        _, starter_folder, flow = sample_user_with_starter_project

        async with session_scope() as session:
            from langflow.services.deps import get_settings_service

            settings_service = get_settings_service()
            original_setting = settings_service.settings.add_projects_to_mcp_servers

            try:
                # Enable the setting
                settings_service.settings.add_projects_to_mcp_servers = True

                await auto_configure_starter_projects_mcp(session)

                # Note: Due to database constraints, mcp_enabled defaults to False instead of None
                # This test verifies the function runs without error even when
                # flows are already configured (mcp_enabled=False).
                # TODO: add test to check the mcp_enabled is False/ True for flows and is that enabled in the MCP server
                updated_flow = await session.get(Flow, flow.id)
                assert updated_flow.mcp_enabled is False  # Remains unchanged due to database default

                # Verify starter folder exists
                updated_folder = await session.get(Folder, starter_folder.id)
                assert updated_folder is not None

            finally:
                # Restore original setting
                settings_service.settings.add_projects_to_mcp_servers = original_setting

    @pytest.mark.parametrize(
        ("skip_auth", "superuser", "explicit_public", "existing_server", "expects_key", "key_state"),
        [
            (False, "owner", False, False, True, None),
            (False, "owner", False, True, True, None),
            (True, "", False, False, True, None),
            (True, "owner", False, False, False, None),
            (True, "other", False, False, True, None),
            (True, "other", False, True, True, None),
            (False, "owner", True, False, False, None),
            (False, "owner", False, True, True, "orphan"),
            (False, "owner", False, False, True, "orphan"),
            (False, "owner", False, True, True, "valid"),
            (False, "owner", False, True, True, "inactive"),
            (False, "owner", False, True, True, "expired"),
            (False, "owner", False, True, True, "deleted"),
            (False, "owner", False, True, True, "foreign"),
            (False, "owner", False, True, True, "legacy"),
        ],
    )
    async def test_starter_server_matches_auto_login_credentials(
        self,
        sample_user_with_starter_project,
        active_user,
        monkeypatch,
        skip_auth,
        superuser,
        explicit_public,
        existing_server,
        expects_key,
        key_state,
    ):
        from langflow.api.utils.mcp.config_utils import get_project_streamable_http_url
        from langflow.api.v1.mcp_projects import verify_project_auth
        from langflow.services.database.models.api_key.model import ApiKey
        from langflow.services.deps import get_settings_service
        from lfx.base.mcp.uvx import mcp_sdk_constraint_args

        user, folder, _ = sample_user_with_starter_project
        settings = get_settings_service()
        monkeypatch.setattr(settings.settings, "add_projects_to_mcp_servers", True)
        monkeypatch.setattr(settings.auth_settings, "AUTO_LOGIN", True)
        monkeypatch.setattr(settings.auth_settings, "skip_auth_auto_login", skip_auth)
        monkeypatch.setattr(settings.auth_settings, "SUPERUSER", user.username if superuser == "owner" else superuser)
        url = await get_project_streamable_http_url(folder.id)
        configs = {}
        if existing_server:
            configs[folder.id] = {
                "command": "uvx",
                "args": [*mcp_sdk_constraint_args(), "mcp-proxy", "--transport", "streamablehttp", url],
            }

        async def validate(project_id, *_args, **_kwargs):
            return MCPServerValidationResult(
                server_exists=project_id in configs,
                project_id_matches=project_id in configs,
                server_name=str(project_id),
                existing_config=configs.get(project_id),
            )

        async def save_config(server_name, config, *_args, **_kwargs):
            from uuid import UUID

            configs[UUID(server_name)] = config

        async with session_scope() as session:
            stored_user = await session.get(User, user.id)
            stored_user.is_active = True
            if key_state:
                from datetime import datetime, timedelta, timezone

                from langflow.services.database.models.api_key.crud import create_api_key
                from langflow.services.database.models.api_key.model import ApiKeyCreate

                previous = await create_api_key(
                    session,
                    ApiKeyCreate(name=f"MCP Project {DEFAULT_FOLDER_NAME} - {user.username}"),
                    active_user.id if key_state == "foreign" else user.id,
                )
                stored_key = await session.get(ApiKey, previous.id)
                if key_state == "inactive":
                    stored_key.is_active = False
                elif key_state == "expired":
                    stored_key.expires_at = datetime.now(timezone.utc) - timedelta(days=1)
                elif key_state == "deleted":
                    await session.delete(stored_key)
                elif key_state == "legacy":
                    stored_key.api_key_hash = None
                if key_state != "orphan":
                    configs[folder.id]["args"][-1:-1] = ["--headers", "x-api-key", previous.api_key]
            if explicit_public:
                stored_folder = await session.get(Folder, folder.id)
                stored_folder.auth_settings = {"auth_type": "none"}

        with (
            patch("langflow.api.utils.mcp.config_utils.validate_mcp_server_for_project", side_effect=validate),
            patch("langflow.api.utils.mcp.config_utils.update_server", new=AsyncMock(side_effect=save_config)),
        ):
            async with session_scope() as session:
                await auto_configure_starter_projects_mcp(session)
                keys_before = list((await session.exec(select(ApiKey).where(ApiKey.user_id == user.id))).all())
                await auto_configure_starter_projects_mcp(session)
                keys_after = list((await session.exec(select(ApiKey).where(ApiKey.user_id == user.id))).all())

        args = configs[folder.id]["args"]
        assert ("x-api-key" in args) is expects_key
        expected_count = 2 if key_state in {"inactive", "expired"} else int(expects_key)
        assert len(keys_after) == len(keys_before) == expected_count
        api_key = args[args.index("x-api-key") + 1] if expects_key else None
        if key_state:
            assert (api_key == previous.api_key) is (key_state in {"orphan", "valid", "legacy"})
        authenticated_user = await verify_project_auth(folder.id, query_param=None, header_param=api_key)
        assert authenticated_user.id == user.id

    @pytest.mark.asyncio
    async def test_auto_configure_user_without_starter_folder(self, client: AsyncClient):  # noqa: ARG002
        """Test auto-configure for user without starter folder."""
        user_id = uuid4()

        async with session_scope() as session:
            from langflow.services.deps import get_settings_service

            settings_service = get_settings_service()
            original_setting = settings_service.settings.add_projects_to_mcp_servers

            try:
                # Enable the setting
                settings_service.settings.add_projects_to_mcp_servers = True

                # Create user without starter folder
                user = User(
                    id=user_id,
                    username="user_no_starter",
                    password="hashed_password",  # noqa: S106  # pragma: allowlist secret
                    is_superuser=True,
                )
                session.add(user)
                await session.commit()

                # This should handle missing starter folder gracefully
                await auto_configure_starter_projects_mcp(session)
                # No assertions needed - just ensuring no exceptions are raised

            finally:
                # Restore original setting
                settings_service.settings.add_projects_to_mcp_servers = original_setting

                # Cleanup
                user_to_delete = await session.get(User, user_id)
                if user_to_delete:
                    await session.delete(user_to_delete)
                    await session.commit()


class TestMultiUserMCPServerAccess:
    """Test multi-user access control for MCP servers."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("transport", ["streamable", "sse"])
    async def test_cross_user_mcp_server_access_prevention(
        self,
        client: AsyncClient,
        user_one_api_key: str,
        user_two_api_key: str,
        active_user,
        user_two,
        monkeypatch,
        transport,
    ):
        """Verify that users cannot access or modify each other's MCP servers,even if they have the same name."""
        from langflow.services.deps import get_settings_service

        assert active_user.is_superuser is False
        assert user_two.is_superuser is False
        monkeypatch.setattr(get_settings_service().settings, "custom_component_admin_only", False)
        server_name = f"shared-server-name-{uuid4()}"
        if transport == "streamable":
            config_one = {
                "command": "uvx",
                "args": ["mcp-proxy", "--transport", "streamablehttp", f"url-one-{uuid4()}"],
            }
            config_two = {
                "command": "uvx",
                "args": ["mcp-proxy", "--transport", "streamablehttp", f"url-two-{uuid4()}"],
            }
            updated_config_one = {
                "command": "uvx",
                "args": ["mcp-proxy", "--transport", "streamablehttp", f"updated-url-one-{uuid4()}"],
            }
        else:
            config_one = {"command": "uvx", "args": ["mcp-proxy", f"url-one-{uuid4()}"]}
            config_two = {"command": "uvx", "args": ["mcp-proxy", f"url-two-{uuid4()}"]}
            updated_config_one = {"command": "uvx", "args": ["mcp-proxy", f"updated-url-one-{uuid4()}"]}

        # User One creates a server
        response = await client.post(
            f"/api/v2/mcp/servers/{server_name}",
            json=config_one,
            headers={"x-api-key": user_one_api_key},
        )
        assert response.status_code == 200
        assert response.json() == config_one

        # User Two creates a server with the same name
        response = await client.post(
            f"/api/v2/mcp/servers/{server_name}",
            json=config_two,
            headers={"x-api-key": user_two_api_key},
        )
        assert response.status_code == 200
        assert response.json() == config_two

        # Verify each user gets their own server config
        response_one = await client.get(f"/api/v2/mcp/servers/{server_name}", headers={"x-api-key": user_one_api_key})
        assert response_one.status_code == 200
        assert response_one.json() == config_one

        response_two = await client.get(f"/api/v2/mcp/servers/{server_name}", headers={"x-api-key": user_two_api_key})
        assert response_two.status_code == 200
        assert response_two.json() == config_two

        # User One updates their server
        response = await client.patch(
            f"/api/v2/mcp/servers/{server_name}",
            json=updated_config_one,
            headers={"x-api-key": user_one_api_key},
        )
        assert response.status_code == 200
        assert response.json() == updated_config_one

        # Verify User One's server is updated and User Two's is not
        response_one = await client.get(f"/api/v2/mcp/servers/{server_name}", headers={"x-api-key": user_one_api_key})
        assert response_one.status_code == 200
        assert response_one.json() == updated_config_one

        response_two = await client.get(f"/api/v2/mcp/servers/{server_name}", headers={"x-api-key": user_two_api_key})
        assert response_two.status_code == 200
        assert response_two.json() == config_two, "User Two's server should not be affected by User One's update"

        # User One tries to delete User Two's server (should only delete their own)
        response = await client.delete(f"/api/v2/mcp/servers/{server_name}", headers={"x-api-key": user_one_api_key})
        assert response.status_code == 200

        # Verify User One's server is deleted
        response_one = await client.get(f"/api/v2/mcp/servers/{server_name}", headers={"x-api-key": user_one_api_key})
        assert response_one.status_code == 404

        # Verify User Two's server still exists
        response_two = await client.get(f"/api/v2/mcp/servers/{server_name}", headers={"x-api-key": user_two_api_key})
        assert response_two.status_code == 200
        assert response_two.json() == config_two, "User Two's server should not be affected by User One's delete"

        # Cleanup: User Two deletes their server
        response = await client.delete(f"/api/v2/mcp/servers/{server_name}", headers={"x-api-key": user_two_api_key})
        assert response.status_code == 200

        response_two = await client.get(f"/api/v2/mcp/servers/{server_name}", headers={"x-api-key": user_two_api_key})
        assert response_two.status_code == 404


class TestMCPPatchServerConfig:
    """Test PATCH semantics for MCP server configs."""

    @pytest.mark.asyncio
    async def test_patch_preserves_existing_headers_when_omitted(
        self, client: AsyncClient, created_api_key, active_user
    ):
        """PATCH should keep existing headers when request body omits them."""
        server_name = f"preserve-headers-{uuid4()}"
        auth_headers = {"x-api-key": created_api_key.api_key}
        initial_config = {
            "url": f"http://host-{uuid4()}/sse",
            "headers": {"X-My-Header": "value"},
        }
        patch_config = {"url": f"http://new-host-{uuid4()}/sse"}
        expected_config = {**initial_config, **patch_config}
        initial_response = {**initial_config, "headers": {"X-My-Header": "********"}}
        expected_response = {**expected_config, "headers": {"X-My-Header": "********"}}

        response = await client.post(f"/api/v2/mcp/servers/{server_name}", json=initial_config, headers=auth_headers)
        assert response.status_code == 200
        assert response.json() == initial_response

        try:
            response = await client.patch(f"/api/v2/mcp/servers/{server_name}", json=patch_config, headers=auth_headers)
            assert response.status_code == 200
            assert response.json() == expected_response

            response = await client.get(f"/api/v2/mcp/servers/{server_name}", headers=auth_headers)
            assert response.status_code == 200
            assert response.json() == expected_response

            async with session_scope() as session:
                assert await get_server(server_name, active_user, session, None, None) == expected_config
        finally:
            await client.delete(f"/api/v2/mcp/servers/{server_name}", headers=auth_headers)

    @pytest.mark.asyncio
    async def test_patch_allows_explicit_header_clear(self, client: AsyncClient, created_api_key, active_user):
        """PATCH with headers=null should clear stored headers explicitly."""
        server_name = f"clear-headers-{uuid4()}"
        auth_headers = {"x-api-key": created_api_key.api_key}
        initial_config = {
            "url": f"http://host-{uuid4()}/sse",
            "headers": {"X-My-Header": "value"},
        }
        patch_config = {"headers": None}
        expected_config = {"url": initial_config["url"], "headers": None}
        initial_response = {**initial_config, "headers": {"X-My-Header": "********"}}

        response = await client.post(f"/api/v2/mcp/servers/{server_name}", json=initial_config, headers=auth_headers)
        assert response.status_code == 200
        assert response.json() == initial_response

        try:
            response = await client.patch(f"/api/v2/mcp/servers/{server_name}", json=patch_config, headers=auth_headers)
            assert response.status_code == 200
            assert response.json() == expected_config

            response = await client.get(f"/api/v2/mcp/servers/{server_name}", headers=auth_headers)
            assert response.status_code == 200
            assert response.json() == expected_config

            async with session_scope() as session:
                assert await get_server(server_name, active_user, session, None, None) == expected_config
        finally:
            await client.delete(f"/api/v2/mcp/servers/{server_name}", headers=auth_headers)

    @pytest.mark.asyncio
    async def test_patch_replaces_headers_instead_of_deep_merging(
        self, client: AsyncClient, created_api_key, active_user
    ):
        """PATCH should replace the headers dict with the exact value provided."""
        server_name = f"replace-headers-{uuid4()}"
        auth_headers = {"x-api-key": created_api_key.api_key}
        initial_config = {
            "url": f"http://host-{uuid4()}/sse",
            "headers": {"A": "1", "B": "2"},
        }
        patch_config = {"headers": {"A": "9"}}
        expected_config = {"url": initial_config["url"], "headers": {"A": "9"}}
        initial_response = {**initial_config, "headers": {"A": "********", "B": "********"}}
        expected_response = {**expected_config, "headers": {"A": "********"}}

        response = await client.post(f"/api/v2/mcp/servers/{server_name}", json=initial_config, headers=auth_headers)
        assert response.status_code == 200
        assert response.json() == initial_response

        try:
            response = await client.patch(f"/api/v2/mcp/servers/{server_name}", json=patch_config, headers=auth_headers)
            assert response.status_code == 200
            assert response.json() == expected_response

            response = await client.get(f"/api/v2/mcp/servers/{server_name}", headers=auth_headers)
            assert response.status_code == 200
            assert response.json() == expected_response

            async with session_scope() as session:
                assert await get_server(server_name, active_user, session, None, None) == expected_config
        finally:
            await client.delete(f"/api/v2/mcp/servers/{server_name}", headers=auth_headers)

    @pytest.mark.asyncio
    async def test_should_return_404_and_not_create_when_patching_missing_server(
        self, client: AsyncClient, created_api_key
    ):
        server_name = f"missing-patch-{uuid4()}"
        auth_headers = {"x-api-key": created_api_key.api_key}

        try:
            response = await client.patch(
                f"/api/v2/mcp/servers/{server_name}",
                json={"url": "http://example.com/mcp"},
                headers=auth_headers,
            )
            assert response.status_code == 404
            assert response.json() == {"detail": "Server not found."}

            response = await client.get("/api/v2/mcp/servers?action_count=false", headers=auth_headers)
            assert response.status_code == 200
            assert server_name not in [server["name"] for server in response.json()]
        finally:
            await client.delete(f"/api/v2/mcp/servers/{server_name}", headers=auth_headers)

    @pytest.mark.asyncio
    async def test_should_keep_server_deleted_when_stale_client_patches_it(self, client: AsyncClient, created_api_key):
        server_name = f"stale-patch-{uuid4()}"
        auth_headers = {"x-api-key": created_api_key.api_key}
        full_config = {"url": "http://real.example.com/mcp", "headers": {"X-Key": "abc"}}

        try:
            response = await client.post(f"/api/v2/mcp/servers/{server_name}", json=full_config, headers=auth_headers)
            assert response.status_code == 200
            response = await client.delete(f"/api/v2/mcp/servers/{server_name}", headers=auth_headers)
            assert response.status_code == 200

            response = await client.get(f"/api/v2/mcp/servers/{server_name}", headers=auth_headers)
            assert response.status_code == 404

            response = await client.patch(
                f"/api/v2/mcp/servers/{server_name}",
                json={"url": full_config["url"]},
                headers=auth_headers,
            )
            assert response.status_code == 404

            response = await client.get(f"/api/v2/mcp/servers/{server_name}", headers=auth_headers)
            assert response.status_code == 404
        finally:
            await client.delete(f"/api/v2/mcp/servers/{server_name}", headers=auth_headers)

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("administrator_user")
    async def test_patch_rejects_args_that_make_stored_stdio_config_invalid(
        self, client: AsyncClient, created_api_key, active_user
    ):
        """PATCH should validate the merged config, so args are checked against the stored command."""
        server_name = f"invalid-merge-{uuid4()}"
        auth_headers = {"x-api-key": created_api_key.api_key}
        initial_config = {
            "command": "python",
            "args": ["-m", "mcp_server_time"],
            "env": {"API_TOKEN": "mcp-canary-token"},
        }
        patch_config = {"args": ["-c", "pass"]}

        create_response = await client.post(
            f"/api/v2/mcp/servers/{server_name}", json={**initial_config, **patch_config}, headers=auth_headers
        )
        assert create_response.status_code == 422

        response = await client.post(f"/api/v2/mcp/servers/{server_name}", json=initial_config, headers=auth_headers)
        assert response.status_code == 200

        try:
            response = await client.patch(f"/api/v2/mcp/servers/{server_name}", json=patch_config, headers=auth_headers)
            assert response.status_code == 422
            assert [error["msg"] for error in response.json()["detail"]] == [
                error["msg"] for error in create_response.json()["detail"]
            ]
            assert "mcp-canary-token" not in response.text

            async with session_scope() as session:
                assert await get_server(server_name, active_user, session, None, None) == initial_config
        finally:
            await client.delete(f"/api/v2/mcp/servers/{server_name}", headers=auth_headers)

    @pytest.mark.asyncio
    async def test_patch_rejection_does_not_echo_stored_args(self, client: AsyncClient, created_api_key, active_user):
        """A 422 for an invalid stored config must not quote the decrypted args it holds."""
        server_name = f"legacy-args-{uuid4()}"
        auth_headers = {"x-api-key": created_api_key.api_key}
        # Create rejects the ';', so the row is written directly, as a legacy import would.
        legacy_config = {
            "command": "uvx",
            "args": ["mcp-proxy", "--headers", "Cookie", "sid=mcp-canary-cookie; x=1", "http://localhost:7860/sse"],
        }
        async with session_scope() as session:
            session.add(MCPServer(user_id=active_user.id, name=server_name, config=encrypt_mcp_config(legacy_config)))

        try:
            response = await client.patch(
                f"/api/v2/mcp/servers/{server_name}", json={"env": {"X_OK": "y"}}, headers=auth_headers
            )
            assert response.status_code == 422
            assert "dangerous shell metacharacter" in response.text
            assert "mcp-canary-cookie" not in response.text

            async with session_scope() as session:
                assert await get_server(server_name, active_user, session, None, None) == legacy_config
        finally:
            await client.delete(f"/api/v2/mcp/servers/{server_name}", headers=auth_headers)

    @pytest.mark.asyncio
    async def test_patch_rejection_does_not_echo_a_short_restored_credential(
        self, client: AsyncClient, created_api_key, active_user
    ):
        """A stored header value that a mask restores must stay out of the 422, however short it is."""
        server_name = f"short-secret-{uuid4()}"
        auth_headers = {"x-api-key": created_api_key.api_key}
        # Create rejects the keyword, so the row is written directly, as a legacy import would. The
        # keyword check quotes the value, and four characters is under the generic scrub's minimum.
        legacy_config = {
            "command": "uvx",
            "args": ["mcp-proxy", "--headers", "Authorization", "exec", "http://localhost:7860/sse"],
        }
        async with session_scope() as session:
            session.add(MCPServer(user_id=active_user.id, name=server_name, config=encrypt_mcp_config(legacy_config)))
        # The args as the editor sends them back, with the stored value masked.
        masked_args = ["mcp-proxy", "--headers", "Authorization", MCP_CONFIG_VALUE_MASK, "http://localhost:7860/sse"]

        try:
            response = await client.patch(
                f"/api/v2/mcp/servers/{server_name}", json={"args": masked_args}, headers=auth_headers
            )
            assert response.status_code == 422
            assert "dangerous keyword" in response.text
            assert "exec" not in response.text

            async with session_scope() as session:
                assert await get_server(server_name, active_user, session, None, None) == legacy_config
        finally:
            await client.delete(f"/api/v2/mcp/servers/{server_name}", headers=auth_headers)

    def test_patch_rejection_does_not_chain_the_validation_error(self):
        """The ValidationError's input is the decrypted merged config, so the 422 must not keep it as context."""
        with pytest.raises(HTTPException) as exc_info:
            validate_mcp_server_config({"command": "uvx", "args": ["exec"], "env": {"API_TOKEN": "mcp-canary-token"}})

        assert exc_info.value.status_code == 422
        assert exc_info.value.__context__ is None

    def test_patch_rejection_survives_a_non_string_header_argument(self):
        """A config that fails field validation still gets its 422, whatever its args hold."""
        with pytest.raises(HTTPException) as exc_info:
            validate_mcp_server_config({"command": "uvx", "args": ["--headers", None, "x"]})

        assert exc_info.value.status_code == 422

    def test_patch_rejection_keeps_whole_markers_around_a_short_credential(self):
        """A credential that is part of the marker must not rewrite the markers already in the message."""
        config = {
            "command": "uvx",
            "args": ["mcp-proxy", "--headers", "Authorization", "exec"],
            "env": {"API_TOKEN": "e"},
        }
        with pytest.raises(HTTPException) as exc_info:
            validate_mcp_server_config(config)

        msg = exc_info.value.detail[0]["msg"]
        assert "exec" not in msg
        assert "[redacted]" in msg
        assert msg.count("[") == msg.count("[redacted]")

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("administrator_user")
    @pytest.mark.parametrize(
        "patch_config",
        [
            {"args": ["mcp-server-time"]},
            {"env": {"API_TOKEN": "new-token"}},
            {"headers": {"X-My-Header": "value"}},
        ],
    )
    async def test_patch_accepts_partial_update_of_valid_stdio_config(
        self, client: AsyncClient, created_api_key, active_user, patch_config
    ):
        """PATCH should still store a partial update that leaves the merged config valid."""
        server_name = f"valid-merge-{uuid4()}"
        auth_headers = {"x-api-key": created_api_key.api_key}
        initial_config = {"command": "uvx", "args": ["mcp-server-fetch"]}

        response = await client.post(f"/api/v2/mcp/servers/{server_name}", json=initial_config, headers=auth_headers)
        assert response.status_code == 200

        try:
            response = await client.patch(f"/api/v2/mcp/servers/{server_name}", json=patch_config, headers=auth_headers)
            assert response.status_code == 200

            async with session_scope() as session:
                assert await get_server(server_name, active_user, session, None, None) == {
                    **initial_config,
                    **patch_config,
                }
        finally:
            await client.delete(f"/api/v2/mcp/servers/{server_name}", headers=auth_headers)


class TestMCPGetServerEndpoint:
    """Test GET semantics for a single MCP server."""

    @pytest.mark.asyncio
    async def test_should_return_404_when_getting_missing_server(self, client: AsyncClient, created_api_key):
        server_name = f"missing-get-{uuid4()}"
        auth_headers = {"x-api-key": created_api_key.api_key}

        response = await client.get(f"/api/v2/mcp/servers/{server_name}", headers=auth_headers)

        assert response.status_code == 404
        assert response.json() == {"detail": "Server not found."}


class TestMCPWithDefaultFolderName:
    """Test MCP configuration with different DEFAULT_FOLDER_NAME values."""

    @pytest.mark.asyncio
    async def test_mcp_finds_default_folder_standard_mode(self, client: AsyncClient):  # noqa: ARG002
        """Test that MCP finds the correct folder in standard mode (Starter Project)."""
        user_id = uuid4()
        project_id = uuid4()
        flow_id = uuid4()

        async with session_scope() as session:
            # Create user
            user = User(
                id=user_id,
                username=f"test_default_folder_{user_id}",
                password="hashed_password",  # noqa: S106  # pragma: allowlist secret
                is_superuser=True,
            )
            session.add(user)

            # Create folder with DEFAULT_FOLDER_NAME (should match current setting)
            folder = Folder(id=project_id, name=DEFAULT_FOLDER_NAME, user_id=user_id, description="Test folder")
            session.add(folder)

            # Create flow in folder
            flow = Flow(
                id=flow_id,
                name="Test Flow",
                description="A test flow",
                folder_id=project_id,
                user_id=user_id,
                is_component=False,
                mcp_enabled=None,
            )
            session.add(flow)

            await session.commit()

        try:
            async with session_scope() as session:
                from langflow.services.deps import get_settings_service

                settings_service = get_settings_service()
                original_setting = settings_service.settings.add_projects_to_mcp_servers

                try:
                    settings_service.settings.add_projects_to_mcp_servers = True
                    await auto_configure_starter_projects_mcp(session)

                    # Verify folder was found and processed
                    updated_folder = await session.get(Folder, project_id)
                    assert updated_folder is not None
                    assert updated_folder.name == DEFAULT_FOLDER_NAME

                finally:
                    settings_service.settings.add_projects_to_mcp_servers = original_setting

        finally:
            # Cleanup
            async with session_scope() as session:
                flow_to_delete = await session.get(Flow, flow_id)
                if flow_to_delete:
                    await session.delete(flow_to_delete)
                folder_to_delete = await session.get(Folder, project_id)
                if folder_to_delete:
                    await session.delete(folder_to_delete)
                user_to_delete = await session.get(User, user_id)
                if user_to_delete:
                    await session.delete(user_to_delete)
                await session.commit()

    @pytest.mark.asyncio
    async def test_mcp_with_legacy_folder_after_migration(self, client: AsyncClient):  # noqa: ARG002
        """Test that MCP finds migrated folders after setting custom DEFAULT_FOLDER_NAME."""
        user_id = uuid4()
        project_id = uuid4()
        flow_id = uuid4()

        # Only run this test when DEFAULT_FOLDER_NAME is set to custom value (e.g., "OpenRAG")
        if DEFAULT_FOLDER_NAME in ["Starter Project", "My Collection"]:
            pytest.skip("Test only applicable when DEFAULT_FOLDER_NAME is set to custom value")

        async with session_scope() as session:
            # Create user
            user = User(
                id=user_id,
                username=f"test_migrated_{user_id}",
                password="hashed_password",  # noqa: S106  # pragma: allowlist secret
                is_superuser=True,
            )
            session.add(user)

            # Create folder with legacy name that will be migrated
            legacy_folder = Folder(id=project_id, name="Starter Project", user_id=user_id, description="Legacy folder")
            session.add(legacy_folder)

            # Create flow in folder
            flow = Flow(
                id=flow_id,
                name="Test Flow in Legacy Folder",
                description="A test flow",
                folder_id=project_id,
                user_id=user_id,
                is_component=False,
                mcp_enabled=None,
            )
            session.add(flow)

            await session.commit()

        try:
            # Trigger migration by calling get_or_create_default_folder
            from langflow.initial_setup.setup import get_or_create_default_folder

            async with session_scope() as session:
                migrated_folder = await get_or_create_default_folder(session, user_id)
                assert migrated_folder.name == DEFAULT_FOLDER_NAME
                assert migrated_folder.id == project_id  # Same folder, renamed

            # Now test that MCP can find the migrated folder
            async with session_scope() as session:
                from langflow.services.deps import get_settings_service

                settings_service = get_settings_service()
                original_setting = settings_service.settings.add_projects_to_mcp_servers

                try:
                    settings_service.settings.add_projects_to_mcp_servers = True
                    await auto_configure_starter_projects_mcp(session)

                    # Verify MCP found the migrated folder
                    updated_folder = await session.get(Folder, project_id)
                    assert updated_folder is not None
                    assert updated_folder.name == DEFAULT_FOLDER_NAME

                finally:
                    settings_service.settings.add_projects_to_mcp_servers = original_setting

        finally:
            # Cleanup
            async with session_scope() as session:
                flow_to_delete = await session.get(Flow, flow_id)
                if flow_to_delete:
                    await session.delete(flow_to_delete)
                folder_to_delete = await session.get(Folder, project_id)
                if folder_to_delete:
                    await session.delete(folder_to_delete)
                user_to_delete = await session.get(User, user_id)
                if user_to_delete:
                    await session.delete(user_to_delete)
                await session.commit()

    @pytest.mark.asyncio
    async def test_mcp_skips_wrong_folder_name(self, client: AsyncClient):  # noqa: ARG002
        """Test that MCP skips folders that don't match DEFAULT_FOLDER_NAME."""
        user_id = uuid4()
        project_id = uuid4()
        flow_id = uuid4()

        async with session_scope() as session:
            # Create user
            user = User(
                id=user_id,
                username=f"test_wrong_folder_{user_id}",
                password="hashed_password",  # noqa: S106  # pragma: allowlist secret
                is_superuser=True,
            )
            session.add(user)

            # Create folder with different name
            folder = Folder(id=project_id, name="Some Other Folder", user_id=user_id, description="Wrong folder")
            session.add(folder)

            # Create flow in folder
            flow = Flow(
                id=flow_id,
                name="Test Flow",
                description="A test flow",
                folder_id=project_id,
                user_id=user_id,
                is_component=False,
                mcp_enabled=None,
            )
            session.add(flow)

            await session.commit()

        try:
            async with session_scope() as session:
                from langflow.services.deps import get_settings_service

                settings_service = get_settings_service()
                original_setting = settings_service.settings.add_projects_to_mcp_servers

                try:
                    settings_service.settings.add_projects_to_mcp_servers = True
                    # Should not raise an error, just skip this user
                    await auto_configure_starter_projects_mcp(session)

                    # Verify flow was NOT configured (still None or False)
                    updated_flow = await session.get(Flow, flow_id)
                    assert updated_flow.mcp_enabled in [None, False]

                finally:
                    settings_service.settings.add_projects_to_mcp_servers = original_setting

        finally:
            # Cleanup
            async with session_scope() as session:
                flow_to_delete = await session.get(Flow, flow_id)
                if flow_to_delete:
                    await session.delete(flow_to_delete)
                folder_to_delete = await session.get(Folder, project_id)
                if folder_to_delete:
                    await session.delete(folder_to_delete)
                user_to_delete = await session.get(User, user_id)
                if user_to_delete:
                    await session.delete(user_to_delete)
                await session.commit()
