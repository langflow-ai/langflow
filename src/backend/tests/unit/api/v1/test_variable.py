import importlib.util
import socket
import sys
from types import ModuleType, SimpleNamespace
from unittest import mock
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException, status
from httpx import AsyncClient
from langflow.services.variable.constants import CREDENTIAL_TYPE, GENERIC_TYPE

pytestmark = pytest.mark.no_blockbuster


@pytest.fixture(autouse=True)
def fake_langchain_google_genai(monkeypatch):
    if importlib.util.find_spec("langchain_google_genai") is not None:
        return

    langchain_google_genai = ModuleType("langchain_google_genai")

    class ChatGoogleGenerativeAI:
        def __init__(self, *args, **kwargs):
            pass

        def invoke(self, *args, **kwargs):  # noqa: ARG002
            return "test response"

    langchain_google_genai.ChatGoogleGenerativeAI = ChatGoogleGenerativeAI
    monkeypatch.setitem(sys.modules, "langchain_google_genai", langchain_google_genai)


@pytest.fixture
def generic_variable():
    return {
        "name": "test_generic_variable",
        "value": "test_generic_value",
        "type": GENERIC_TYPE,
        "default_fields": ["test_field"],
    }


@pytest.fixture
def credential_variable():
    return {
        "name": "test_credential_variable",
        "value": "test_credential_value",
        "type": CREDENTIAL_TYPE,
        "default_fields": ["test_field"],
    }


@pytest.mark.usefixtures("active_user")
async def test_create_variable(client: AsyncClient, generic_variable, logged_in_headers):
    response = await client.post("api/v1/variables/", json=generic_variable, headers=logged_in_headers)
    result = response.json()

    assert response.status_code == status.HTTP_201_CREATED
    assert generic_variable["name"] == result["name"]
    assert generic_variable["type"] == result["type"]
    assert generic_variable["default_fields"] == result["default_fields"]
    assert "id" in result
    assert result["is_owner"] is True
    assert result["can_manage_shares"] is True
    # GENERIC_TYPE variables should NOT be encrypted (stored as plaintext)
    assert generic_variable["value"] == result["value"]


@pytest.fixture
def post_creation_registry():
    from langflow.services import creation_hooks

    saved = {resource: list(hooks) for resource, hooks in creation_hooks._post_creation_hooks.items()}
    yield creation_hooks
    for resource, hooks in saved.items():
        creation_hooks._post_creation_hooks[resource][:] = hooks


@pytest.mark.usefixtures("active_user")
async def test_create_variable_runs_post_creation_hooks_after_the_row_is_committed(
    post_creation_registry, client: AsyncClient, generic_variable, logged_in_headers, active_user
):
    seen = []

    async def hook(context):
        # A separate session sees the row only if the route committed before calling the hook.
        from langflow.services.database.models.variable.model import Variable
        from langflow.services.deps import session_scope

        async with session_scope() as other:
            seen.append((context, await other.get(Variable, context.resource_id) is not None))

    post_creation_registry.register_post_creation_hook(post_creation_registry.RESOURCE_VARIABLE, hook)

    response = await client.post("api/v1/variables/", json=generic_variable, headers=logged_in_headers)

    assert response.status_code == status.HTTP_201_CREATED
    assert len(seen) == 1
    context, row_was_visible = seen[0]
    assert row_was_visible is True
    assert context.resource == "variable"
    assert context.owner_id == active_user.id
    assert str(context.resource_id) == response.json()["id"]
    assert context.name == generic_variable["name"]


@pytest.mark.usefixtures("active_user")
async def test_create_variable_keeps_the_row_when_a_hook_fails_the_request(
    post_creation_registry, client: AsyncClient, generic_variable, logged_in_headers
):
    async def hook(_context):
        raise HTTPException(status_code=500, detail="follow-up failed")

    post_creation_registry.register_post_creation_hook(post_creation_registry.RESOURCE_VARIABLE, hook)

    response = await client.post("api/v1/variables/", json=generic_variable, headers=logged_in_headers)

    assert response.status_code == 500
    assert response.json()["detail"] == "follow-up failed"
    listed = await client.get("api/v1/variables/", headers=logged_in_headers)
    assert generic_variable["name"] in [item["name"] for item in listed.json()]


@pytest.mark.usefixtures("active_user")
async def test_create_variable__variable_name_already_exists(client: AsyncClient, generic_variable, logged_in_headers):
    await client.post("api/v1/variables/", json=generic_variable, headers=logged_in_headers)

    response = await client.post("api/v1/variables/", json=generic_variable, headers=logged_in_headers)
    result = response.json()

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert "Variable name already exists" in result["detail"]


@pytest.mark.usefixtures("active_user")
async def test_create_variable__variable_name_and_value_cannot_be_empty(
    client: AsyncClient, generic_variable, logged_in_headers
):
    generic_variable["name"] = ""
    generic_variable["value"] = ""

    response = await client.post("api/v1/variables/", json=generic_variable, headers=logged_in_headers)
    result = response.json()

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert "Variable name and value cannot be empty" in result["detail"]


@pytest.mark.usefixtures("active_user")
async def test_create_variable__variable_name_cannot_be_empty(client: AsyncClient, generic_variable, logged_in_headers):
    generic_variable["name"] = ""

    response = await client.post("api/v1/variables/", json=generic_variable, headers=logged_in_headers)
    result = response.json()

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert "Variable name cannot be empty" in result["detail"]


@pytest.mark.usefixtures("active_user")
async def test_create_variable__variable_value_cannot_be_empty(
    client: AsyncClient, generic_variable, logged_in_headers
):
    generic_variable["value"] = ""

    response = await client.post("api/v1/variables/", json=generic_variable, headers=logged_in_headers)
    result = response.json()

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert "Variable value cannot be empty" in result["detail"]


@pytest.mark.usefixtures("active_user")
async def test_create_variable__httpexception(client: AsyncClient, credential_variable, logged_in_headers):
    status_code = 418
    generic_message = "I'm a teapot"

    with mock.patch("langflow.services.auth.utils.encrypt_api_key") as m:
        m.side_effect = HTTPException(status_code=status_code, detail=generic_message)
        response = await client.post("api/v1/variables/", json=credential_variable, headers=logged_in_headers)
        result = response.json()

        assert response.status_code == status.HTTP_418_IM_A_TEAPOT
        assert generic_message in result["detail"]


@pytest.mark.usefixtures("active_user")
async def test_create_variable__exception(client: AsyncClient, credential_variable, logged_in_headers):
    generic_message = "Generic error message"

    with mock.patch("langflow.services.auth.utils.encrypt_api_key") as m:
        m.side_effect = Exception(generic_message)
        response = await client.post("api/v1/variables/", json=credential_variable, headers=logged_in_headers)
        result = response.json()

        assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
        assert generic_message in result["detail"]


@pytest.mark.usefixtures("active_user")
async def test_read_variables(client: AsyncClient, generic_variable, credential_variable, logged_in_headers):
    # Create a generic variable
    create_response = await client.post("api/v1/variables/", json=generic_variable, headers=logged_in_headers)
    assert create_response.status_code == status.HTTP_201_CREATED

    # Create a credential variable
    create_response = await client.post("api/v1/variables/", json=credential_variable, headers=logged_in_headers)
    assert create_response.status_code == status.HTTP_201_CREATED

    response = await client.get("api/v1/variables/", headers=logged_in_headers)
    result = response.json()

    assert response.status_code == status.HTTP_200_OK

    # Check both variables exist
    assert generic_variable["name"] in [r["name"] for r in result]
    assert credential_variable["name"] in [r["name"] for r in result]

    # Assert that credentials are not decrypted and generic are decrypted
    credential_read = next(r for r in result if r["name"] == credential_variable["name"])
    generic_read = next(r for r in result if r["name"] == generic_variable["name"])

    # Credential variables should remain encrypted (value should be different)
    assert credential_read["type"] == CREDENTIAL_TYPE
    assert credential_read["value"] != credential_variable["value"]
    assert credential_read["has_value"] is True

    # Generic variables should be decrypted (value should match original)
    assert generic_read["type"] == GENERIC_TYPE
    assert generic_read["value"] == generic_variable["value"]
    assert generic_read["has_value"] is True


@pytest.mark.usefixtures("active_user")
async def test_read_variables__empty(client: AsyncClient, logged_in_headers):
    all_variables = await client.get("api/v1/variables/", headers=logged_in_headers)
    all_variables = all_variables.json()
    for variable in all_variables:
        await client.delete(f"api/v1/variables/{variable.get('id')}", headers=logged_in_headers)

    response = await client.get("api/v1/variables/", headers=logged_in_headers)
    result = response.json()

    assert response.status_code == status.HTTP_200_OK
    assert result == []


@pytest.mark.usefixtures("active_user")
async def test_read_variables__(client: AsyncClient, logged_in_headers):
    """When the variable service raises (e.g. DB error), the list endpoint returns 500."""
    generic_message = "Generic error message"

    with mock.patch(
        "langflow.services.variable.service.DatabaseVariableService.get_all",
        new_callable=mock.AsyncMock,
        side_effect=Exception(generic_message),
    ):
        response = await client.get("api/v1/variables/", headers=logged_in_headers)

    assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
    assert generic_message in response.json().get("detail", "")


@pytest.mark.usefixtures("active_user")
async def test_update_variable(client: AsyncClient, generic_variable, logged_in_headers):
    saved = await client.post("api/v1/variables/", json=generic_variable, headers=logged_in_headers)
    saved = saved.json()
    generic_variable["id"] = saved.get("id")
    generic_variable["name"] = "new_name"
    generic_variable["value"] = "new_value"
    generic_variable["type"] = GENERIC_TYPE  # Ensure we keep it as GENERIC_TYPE
    generic_variable["default_fields"] = ["new_field"]

    response = await client.patch(
        f"api/v1/variables/{saved.get('id')}", json=generic_variable, headers=logged_in_headers
    )
    result = response.json()

    assert response.status_code == status.HTTP_200_OK
    assert saved["id"] == result["id"]
    assert saved["name"] != result["name"]
    assert saved["default_fields"] != result["default_fields"]


@pytest.mark.usefixtures("active_user")
async def test_clear_optional_provider_variable_preserves_identity(client: AsyncClient, logged_in_headers):
    variable = {
        "name": "OPENAI_BASE_URL",
        "value": "https://example.com/v1",
        "type": GENERIC_TYPE,
        "default_fields": [],
    }
    create_response = await client.post("api/v1/variables/", json=variable, headers=logged_in_headers)
    assert create_response.status_code == status.HTTP_201_CREATED
    variable_id = create_response.json()["id"]

    clear_response = await client.patch(
        f"api/v1/variables/{variable_id}",
        json={"id": variable_id, "value": ""},
        headers=logged_in_headers,
    )
    assert clear_response.status_code == status.HTTP_200_OK
    assert clear_response.json()["id"] == variable_id
    assert clear_response.json()["has_value"] is False

    list_response = await client.get("api/v1/variables/", headers=logged_in_headers)
    listed = next(item for item in list_response.json() if item["name"] == "OPENAI_BASE_URL")
    assert listed["id"] == variable_id
    assert listed["value"] == ""
    assert listed["has_value"] is False

    restore_response = await client.patch(
        f"api/v1/variables/{variable_id}",
        json={"id": variable_id, "value": "https://replacement.example/v1"},
        headers=logged_in_headers,
    )
    assert restore_response.status_code == status.HTTP_200_OK
    assert restore_response.json()["id"] == variable_id


@pytest.mark.usefixtures("active_user")
async def test_clear_required_provider_variable_stays_hidden(client: AsyncClient, logged_in_headers):
    variable = {
        "name": "WATSONX_PROJECT_ID",
        "value": "project-id",
        "type": GENERIC_TYPE,
        "default_fields": [],
    }
    create_response = await client.post("api/v1/variables/", json=variable, headers=logged_in_headers)
    assert create_response.status_code == status.HTTP_201_CREATED
    variable_id = create_response.json()["id"]

    clear_response = await client.patch(
        f"api/v1/variables/{variable_id}",
        json={"id": variable_id, "value": ""},
        headers=logged_in_headers,
    )
    assert clear_response.status_code == status.HTTP_200_OK

    list_response = await client.get("api/v1/variables/", headers=logged_in_headers)
    assert not any(item["name"] == "WATSONX_PROJECT_ID" for item in list_response.json())


@pytest.mark.usefixtures("active_user")
async def test_update_variable__exception(client: AsyncClient, generic_variable, logged_in_headers):
    wrong_id = uuid4()
    generic_variable["id"] = str(wrong_id)

    response = await client.patch(f"api/v1/variables/{wrong_id}", json=generic_variable, headers=logged_in_headers)
    result = response.json()

    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert "Variable not found" in result["detail"]


@pytest.mark.usefixtures("active_user")
async def test_update_variable__rename_to_existing_name_returns_400(client: AsyncClient, logged_in_headers):
    first = await client.post(
        "api/v1/variables/",
        json={"name": "first_variable", "value": "first-value", "type": GENERIC_TYPE, "default_fields": []},
        headers=logged_in_headers,
    )
    assert first.status_code == status.HTTP_201_CREATED
    second = await client.post(
        "api/v1/variables/",
        json={"name": "second_variable", "value": "second-value", "type": GENERIC_TYPE, "default_fields": []},
        headers=logged_in_headers,
    )
    assert second.status_code == status.HTTP_201_CREATED

    response = await client.patch(
        f"api/v1/variables/{second.json()['id']}",
        json={"id": second.json()["id"], "name": "first_variable"},
        headers=logged_in_headers,
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert "Variable name already exists" in response.json()["detail"]

    listed = await client.get("api/v1/variables/", headers=logged_in_headers)
    names = [item["name"] for item in listed.json()]
    assert names.count("first_variable") == 1
    assert "second_variable" in names


@pytest.mark.usefixtures("active_user")
async def test_create_variable__concurrent_duplicate_returns_400(
    client: AsyncClient, generic_variable, logged_in_headers
):
    created = await client.post("api/v1/variables/", json=generic_variable, headers=logged_in_headers)
    assert created.status_code == status.HTTP_201_CREATED

    # Simulate the race the pre-check cannot see: another writer created the
    # row after list_variables ran, so the flush hits the unique key (#16683).
    with mock.patch(
        "langflow.services.variable.service.DatabaseVariableService.list_variables",
        new_callable=mock.AsyncMock,
        return_value=[],
    ):
        response = await client.post("api/v1/variables/", json=generic_variable, headers=logged_in_headers)

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert "Variable name already exists" in response.json()["detail"]


@pytest.mark.usefixtures("active_user")
async def test_delete_variable(client: AsyncClient, generic_variable, logged_in_headers):
    response = await client.post("api/v1/variables/", json=generic_variable, headers=logged_in_headers)
    saved = response.json()
    response = await client.delete(f"api/v1/variables/{saved.get('id')}", headers=logged_in_headers)

    assert response.status_code == status.HTTP_204_NO_CONTENT


@pytest.mark.usefixtures("active_user")
async def test_delete_variable_runs_the_deletion_hooks(
    deletion_registry, client: AsyncClient, generic_variable, logged_in_headers, active_user
):
    saved = (await client.post("api/v1/variables/", json=generic_variable, headers=logged_in_headers)).json()
    seen = []

    async def pre(context):
        from langflow.services.database.models.variable.model import Variable

        seen.append(("pre", context, await context.session.get(Variable, context.resource_id) is not None))

    async def post(context):
        from langflow.services.database.models.variable.model import Variable
        from langflow.services.deps import session_scope

        # No session is handed over, and the row is already gone for everyone else: the delete committed.
        async with session_scope() as other:
            seen.append(("post", context, await other.get(Variable, context.resource_id) is not None))

    deletion_registry.register_pre_deletion_hook("variable", pre)
    deletion_registry.register_post_deletion_hook("variable", post)
    response = await client.delete(f"api/v1/variables/{saved['id']}", headers=logged_in_headers)
    assert response.status_code == status.HTTP_204_NO_CONTENT
    await deletion_registry.wait_for_post_deletion_runs()

    assert [(phase, row_visible) for phase, _, row_visible in seen] == [("pre", True), ("post", False)]
    _, pre_context, _ = seen[0]
    _, post_context, _ = seen[1]
    assert pre_context.session is not None
    assert post_context.session is None
    for context in (pre_context, post_context):
        assert context.resource == "variable"
        assert str(context.resource_id) == saved["id"]
        assert context.owner_id == active_user.id
        assert context.name == generic_variable["name"]


@pytest.mark.usefixtures("active_user")
async def test_a_pre_deletion_refusal_keeps_the_variable(
    deletion_registry, client: AsyncClient, generic_variable, logged_in_headers
):
    saved = (await client.post("api/v1/variables/", json=generic_variable, headers=logged_in_headers)).json()
    post_ran = []

    async def refuse(_context):
        raise HTTPException(status_code=409, detail="in use")

    async def post(context):
        post_ran.append(context)

    deletion_registry.register_pre_deletion_hook("variable", refuse)
    deletion_registry.register_post_deletion_hook("variable", post)
    response = await client.delete(f"api/v1/variables/{saved['id']}", headers=logged_in_headers)
    await deletion_registry.wait_for_post_deletion_runs()

    assert response.status_code == status.HTTP_409_CONFLICT
    listed = await client.get("api/v1/variables/", headers=logged_in_headers)
    assert generic_variable["name"] in [item["name"] for item in listed.json()]
    assert post_ran == []


@pytest.mark.usefixtures("active_user")
async def test_delete_variable__not_found(client: AsyncClient, logged_in_headers):
    # A missing variable is a 404 (UUID privacy), consistent with PATCH and with
    # the share-aware deny_to_404 path — not a 500.
    wrong_id = uuid4()

    response = await client.delete(f"api/v1/variables/{wrong_id}", headers=logged_in_headers)

    assert response.status_code == status.HTTP_404_NOT_FOUND


@pytest.mark.usefixtures("active_user")
async def test_create_variable__openai_api_key_validation_success(client: AsyncClient, logged_in_headers):
    """Test successful OpenAI API key validation."""
    # Clean up any existing OPENAI_API_KEY variables
    all_vars = await client.get("api/v1/variables/", headers=logged_in_headers)
    for var in all_vars.json():
        if var.get("name") == "OPENAI_API_KEY":
            await client.delete(f"api/v1/variables/{var['id']}", headers=logged_in_headers)

    openai_variable = {
        "name": "OPENAI_API_KEY",
        "value": "sk-test-key",
        "type": CREDENTIAL_TYPE,
        "default_fields": [],
    }

    # Mock successful OpenAI API call
    with mock.patch("langchain_openai.ChatOpenAI.invoke") as mock_invoke:
        mock_invoke.return_value = "test response"
        response = await client.post("api/v1/variables/", json=openai_variable, headers=logged_in_headers)
        result = response.json()

        assert response.status_code == status.HTTP_201_CREATED
        assert result["name"] == "OPENAI_API_KEY"
        assert mock_invoke.called


@pytest.mark.usefixtures("active_user")
async def test_create_variable__openai_api_key_validation_failure(client: AsyncClient, logged_in_headers):
    """Test failed OpenAI API key validation."""
    # Clean up any existing OPENAI_API_KEY variables
    all_vars = await client.get("api/v1/variables/", headers=logged_in_headers)
    for var in all_vars.json():
        if var.get("name") == "OPENAI_API_KEY":
            await client.delete(f"api/v1/variables/{var['id']}", headers=logged_in_headers)

    openai_variable = {
        "name": "OPENAI_API_KEY",
        "value": "invalid-key",
        "type": CREDENTIAL_TYPE,
        "default_fields": [],
    }

    # Mock failed OpenAI API call with authentication error
    with mock.patch("langchain_openai.ChatOpenAI.invoke") as mock_invoke:
        mock_invoke.side_effect = Exception("401 authentication failed")
        response = await client.post("api/v1/variables/", json=openai_variable, headers=logged_in_headers)
        result = response.json()

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "Invalid API key for OpenAI" in result["detail"]


@pytest.mark.usefixtures("active_user")
async def test_create_variable__anthropic_api_key_validation_success(client: AsyncClient, logged_in_headers):
    """Test successful Anthropic API key validation."""
    # Clean up any existing ANTHROPIC_API_KEY variables
    all_vars = await client.get("api/v1/variables/", headers=logged_in_headers)
    for var in all_vars.json():
        if var.get("name") == "ANTHROPIC_API_KEY":
            await client.delete(f"api/v1/variables/{var['id']}", headers=logged_in_headers)

    anthropic_variable = {
        "name": "ANTHROPIC_API_KEY",
        "value": "sk-ant-test-key",
        "type": CREDENTIAL_TYPE,
        "default_fields": [],
    }

    # Mock successful Anthropic API call
    with mock.patch("langchain_anthropic.ChatAnthropic.invoke") as mock_invoke:
        mock_invoke.return_value = "test response"
        response = await client.post("api/v1/variables/", json=anthropic_variable, headers=logged_in_headers)
        result = response.json()

        assert response.status_code == status.HTTP_201_CREATED
        assert result["name"] == "ANTHROPIC_API_KEY"
        assert mock_invoke.called


@pytest.mark.usefixtures("active_user")
async def test_create_variable__anthropic_api_key_validation_failure(client: AsyncClient, logged_in_headers):
    """Test failed Anthropic API key validation."""
    # Clean up any existing ANTHROPIC_API_KEY variables
    all_vars = await client.get("api/v1/variables/", headers=logged_in_headers)
    for var in all_vars.json():
        if var.get("name") == "ANTHROPIC_API_KEY":
            await client.delete(f"api/v1/variables/{var['id']}", headers=logged_in_headers)

    anthropic_variable = {
        "name": "ANTHROPIC_API_KEY",
        "value": "invalid-key",
        "type": CREDENTIAL_TYPE,
        "default_fields": [],
    }

    # Mock failed Anthropic API call with authentication error
    with mock.patch("langchain_anthropic.ChatAnthropic.invoke") as mock_invoke:
        mock_invoke.side_effect = Exception("Invalid API key provided")
        response = await client.post("api/v1/variables/", json=anthropic_variable, headers=logged_in_headers)
        result = response.json()

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "Invalid API key for Anthropic" in result["detail"]


@pytest.mark.usefixtures("active_user")
async def test_create_variable__google_api_key_validation_success(client: AsyncClient, logged_in_headers):
    """Test successful Google API key validation."""
    # Clean up any existing GOOGLE_API_KEY variables
    all_vars = await client.get("api/v1/variables/", headers=logged_in_headers)
    for var in all_vars.json():
        if var.get("name") == "GOOGLE_API_KEY":
            await client.delete(f"api/v1/variables/{var['id']}", headers=logged_in_headers)

    google_variable = {
        "name": "GOOGLE_API_KEY",
        "value": "test-google-key",
        "type": CREDENTIAL_TYPE,
        "default_fields": [],
    }

    # Mock successful Google API call
    with mock.patch("langchain_google_genai.ChatGoogleGenerativeAI.invoke") as mock_invoke:
        mock_invoke.return_value = "test response"
        response = await client.post("api/v1/variables/", json=google_variable, headers=logged_in_headers)
        result = response.json()

        assert response.status_code == status.HTTP_201_CREATED
        assert result["name"] == "GOOGLE_API_KEY"
        assert mock_invoke.called


@pytest.mark.usefixtures("active_user")
async def test_create_variable__ollama_base_url_validation_success(client: AsyncClient, logged_in_headers):
    """Test successful Ollama base URL validation."""
    # Clean up any existing OLLAMA_BASE_URL variables
    all_vars = await client.get("api/v1/variables/", headers=logged_in_headers)
    for var in all_vars.json():
        if var.get("name") == "OLLAMA_BASE_URL":
            await client.delete(f"api/v1/variables/{var['id']}", headers=logged_in_headers)

    ollama_variable = {
        "name": "OLLAMA_BASE_URL",
        "value": "http://localhost:11434",
        "type": CREDENTIAL_TYPE,
        "default_fields": [],
    }

    # Mock successful Ollama API call
    with mock.patch("requests.get") as mock_get:
        mock_get.return_value.status_code = 200
        mock_get.return_value.json.return_value = {"models": []}
        response = await client.post("api/v1/variables/", json=ollama_variable, headers=logged_in_headers)
        result = response.json()

        assert response.status_code == status.HTTP_201_CREATED
        assert result["name"] == "OLLAMA_BASE_URL"
        assert mock_get.called


@pytest.mark.usefixtures("active_user")
async def test_create_variable__ollama_base_url_validation_failure(client: AsyncClient, logged_in_headers):
    """Test failed Ollama base URL validation."""
    # Clean up any existing OLLAMA_BASE_URL variables
    all_vars = await client.get("api/v1/variables/", headers=logged_in_headers)
    for var in all_vars.json():
        if var.get("name") == "OLLAMA_BASE_URL":
            await client.delete(f"api/v1/variables/{var['id']}", headers=logged_in_headers)

    ollama_variable = {
        "name": "OLLAMA_BASE_URL",
        "value": "http://invalid-url",
        "type": CREDENTIAL_TYPE,
        "default_fields": [],
    }

    # Keep DNS deterministic so SSRF validation reaches the mocked Ollama API call.
    public_address = [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", 0))]
    with (
        mock.patch("socket.getaddrinfo", return_value=public_address),
        mock.patch("requests.get") as mock_get,
    ):
        mock_get.return_value.status_code = 404
        response = await client.post("api/v1/variables/", json=ollama_variable, headers=logged_in_headers)
        result = response.json()

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "Invalid Ollama base URL" in result["detail"]
        assert mock_get.called


@pytest.mark.usefixtures("active_user")
async def test_create_variable__openrouter_api_key_validation_failure(client: AsyncClient, logged_in_headers):
    """Test failed OpenRouter API key validation surfaces as HTTP 400.

    Regression for the bug where saving any string as ``OPENROUTER_API_KEY``
    succeeded with 201 because the validation probe hit OpenRouter's public
    ``/api/v1/models`` endpoint (which returns 200 for any bearer, including
    invalid ones). The fix routes validation through ``/api/v1/auth/key``,
    which returns 401 on invalid keys and turns into a user-facing 400 here.
    """
    # Clean up any existing OPENROUTER_API_KEY variables
    all_vars = await client.get("api/v1/variables/", headers=logged_in_headers)
    for var in all_vars.json():
        if var.get("name") == "OPENROUTER_API_KEY":
            await client.delete(f"api/v1/variables/{var['id']}", headers=logged_in_headers)

    openrouter_variable = {
        "name": "OPENROUTER_API_KEY",
        "value": "sk-or-v1-INVALID_FAKE_KEY",
        "type": CREDENTIAL_TYPE,
        "default_fields": [],
    }

    # Mock the OpenRouter validation endpoint returning 401 for an invalid key
    with mock.patch("requests.get") as mock_get:
        mock_get.return_value.status_code = 401
        mock_get.return_value.raise_for_status.side_effect = AssertionError(
            "raise_for_status should not run when the 401 branch triggers"
        )
        response = await client.post("api/v1/variables/", json=openrouter_variable, headers=logged_in_headers)
        result = response.json()

        # The 401 must be translated into a 400 so the frontend can show a
        # friendly error rather than a silent success.
        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "Invalid OpenRouter API key" in result["detail"]
        # And the call must target the auth-required endpoint, not the
        # public /api/v1/models endpoint that always returns 200.
        called_url = mock_get.call_args.args[0]
        assert called_url == "https://openrouter.ai/api/v1/auth/key"


@pytest.mark.usefixtures("active_user")
async def test_create_variable__openrouter_api_key_validation_success(client: AsyncClient, logged_in_headers):
    """A 200 from the OpenRouter validation endpoint creates the variable."""
    # Clean up any existing OPENROUTER_API_KEY variables
    all_vars = await client.get("api/v1/variables/", headers=logged_in_headers)
    for var in all_vars.json():
        if var.get("name") == "OPENROUTER_API_KEY":
            await client.delete(f"api/v1/variables/{var['id']}", headers=logged_in_headers)

    openrouter_variable = {
        "name": "OPENROUTER_API_KEY",
        "value": "sk-or-v1-valid-fake-key",
        "type": CREDENTIAL_TYPE,
        "default_fields": [],
    }

    with mock.patch("requests.get") as mock_get:
        mock_get.return_value.status_code = 200
        mock_get.return_value.raise_for_status.return_value = None
        response = await client.post("api/v1/variables/", json=openrouter_variable, headers=logged_in_headers)

        assert response.status_code == status.HTTP_201_CREATED
        assert response.json()["name"] == "OPENROUTER_API_KEY"
        called_url = mock_get.call_args.args[0]
        assert called_url == "https://openrouter.ai/api/v1/auth/key"


@pytest.mark.usefixtures("active_user")
async def test_create_variable__model_provider_network_error_allows_creation(client: AsyncClient, logged_in_headers):
    """Test that network errors don't prevent variable creation."""
    # Clean up any existing OPENAI_API_KEY variables
    all_vars = await client.get("api/v1/variables/", headers=logged_in_headers)
    for var in all_vars.json():
        if var.get("name") == "OPENAI_API_KEY":
            await client.delete(f"api/v1/variables/{var['id']}", headers=logged_in_headers)

    openai_variable = {
        "name": "OPENAI_API_KEY",
        "value": "sk-test-key",
        "type": CREDENTIAL_TYPE,
        "default_fields": [],
    }

    # Mock network error (not an auth error)
    with mock.patch("langchain_openai.ChatOpenAI.invoke") as mock_invoke:
        mock_invoke.side_effect = Exception("Network timeout")
        response = await client.post("api/v1/variables/", json=openai_variable, headers=logged_in_headers)

        # Should succeed despite network error
        assert response.status_code == status.HTTP_201_CREATED


@pytest.mark.usefixtures("active_user")
async def test_delete_provider_credential_cleans_up_disabled_models(client: AsyncClient, logged_in_headers):
    """Test that deleting a provider credential cleans up disabled models for that provider."""
    # Clean up any existing OPENAI_API_KEY variables
    all_vars = await client.get("api/v1/variables/", headers=logged_in_headers)
    for var in all_vars.json():
        if var.get("name") == "OPENAI_API_KEY":
            await client.delete(f"api/v1/variables/{var['id']}", headers=logged_in_headers)

    openai_variable = {
        "name": "OPENAI_API_KEY",
        "value": "sk-test-key",
        "type": CREDENTIAL_TYPE,
        "default_fields": [],
    }

    # Mock successful OpenAI API call to create credential
    with mock.patch("langchain_openai.ChatOpenAI.invoke") as mock_invoke:
        mock_invoke.return_value = "test response"
        create_response = await client.post("api/v1/variables/", json=openai_variable, headers=logged_in_headers)
        assert create_response.status_code == status.HTTP_201_CREATED
        created_var = create_response.json()

    # Disable some OpenAI models
    with mock.patch("lfx.base.models.unified_models.validate_model_provider_key"):
        disable_response = await client.post(
            "api/v1/models/enabled_models",
            json=[
                {"provider": "OpenAI", "model_id": "gpt-4", "enabled": False},
                {"provider": "OpenAI", "model_id": "gpt-3.5-turbo", "enabled": False},
            ],
            headers=logged_in_headers,
        )
        assert disable_response.status_code == status.HTTP_200_OK

    # Delete the credential - should clean up disabled models
    delete_response = await client.delete(f"api/v1/variables/{created_var['id']}", headers=logged_in_headers)
    assert delete_response.status_code == status.HTTP_204_NO_CONTENT

    # Verify disabled models are cleaned up - check that the disabled models variable is gone or cleared
    all_vars_after = await client.get("api/v1/variables/", headers=logged_in_headers)
    disabled_models_var = next(
        (v for v in all_vars_after.json() if v.get("name") == "__disabled_models__"),
        None,
    )
    # Either the variable should be gone, or it should not contain OpenAI models
    if disabled_models_var and disabled_models_var.get("value"):
        import json

        disabled_models = json.loads(disabled_models_var["value"])
        assert "gpt-4" not in disabled_models
        assert "gpt-3.5-turbo" not in disabled_models


@pytest.mark.usefixtures("active_user")
async def test_delete_provider_credential_cleans_up_enabled_models(client: AsyncClient, logged_in_headers):
    """Test that deleting a provider credential cleans up explicitly enabled models for that provider."""
    # Clean up any existing OPENAI_API_KEY variables
    all_vars = await client.get("api/v1/variables/", headers=logged_in_headers)
    for var in all_vars.json():
        if var.get("name") == "OPENAI_API_KEY":
            await client.delete(f"api/v1/variables/{var['id']}", headers=logged_in_headers)

    openai_variable = {
        "name": "OPENAI_API_KEY",
        "value": "sk-test-key",
        "type": CREDENTIAL_TYPE,
        "default_fields": [],
    }

    # Mock successful OpenAI API call to create credential
    with mock.patch("langchain_openai.ChatOpenAI.invoke") as mock_invoke:
        mock_invoke.return_value = "test response"
        create_response = await client.post("api/v1/variables/", json=openai_variable, headers=logged_in_headers)
        assert create_response.status_code == status.HTTP_201_CREATED
        created_var = create_response.json()

    # Enable some non-default OpenAI models (explicitly enable models that aren't default)
    with mock.patch("lfx.base.models.unified_models.validate_model_provider_key"):
        enable_response = await client.post(
            "api/v1/models/enabled_models",
            json=[
                {"provider": "OpenAI", "model_id": "gpt-4.1-mini", "enabled": True},
            ],
            headers=logged_in_headers,
        )
        assert enable_response.status_code == status.HTTP_200_OK

    # Delete the credential - should clean up enabled models
    delete_response = await client.delete(f"api/v1/variables/{created_var['id']}", headers=logged_in_headers)
    assert delete_response.status_code == status.HTTP_204_NO_CONTENT

    # Verify enabled models are cleaned up
    all_vars_after = await client.get("api/v1/variables/", headers=logged_in_headers)
    enabled_models_var = next(
        (v for v in all_vars_after.json() if v.get("name") == "__enabled_models__"),
        None,
    )
    # Either the variable should be gone, or it should not contain OpenAI models
    if enabled_models_var and enabled_models_var.get("value"):
        import json

        enabled_models = json.loads(enabled_models_var["value"])
        assert "gpt-4.1-mini" not in enabled_models


@pytest.mark.usefixtures("active_user")
async def test_delete_non_provider_credential_does_not_cleanup_models(client: AsyncClient, logged_in_headers):
    """Test that deleting a non-provider credential does not affect model lists."""
    # Create a generic variable (not a provider credential)
    generic_variable = {
        "name": "MY_CUSTOM_VAR",
        "value": "custom_value",
        "type": GENERIC_TYPE,
        "default_fields": [],
    }

    create_response = await client.post("api/v1/variables/", json=generic_variable, headers=logged_in_headers)
    assert create_response.status_code == status.HTTP_201_CREATED
    created_var = create_response.json()

    # Delete the variable - should not trigger any cleanup
    delete_response = await client.delete(f"api/v1/variables/{created_var['id']}", headers=logged_in_headers)
    assert delete_response.status_code == status.HTTP_204_NO_CONTENT


@pytest.mark.usefixtures("active_user")
async def test_detect_env_vars_endpoint__returns_detected_names(client: AsyncClient, logged_in_headers):
    flow_version_id = uuid4()
    flow_version = SimpleNamespace(
        data={
            "nodes": [
                {
                    "data": {
                        "node": {
                            "template": {
                                "api_key": {"load_from_db": True, "value": "  MY_OPENAI_KEY  "},
                            }
                        }
                    }
                }
            ]
        }
    )
    variable_service = SimpleNamespace(list_variables=mock.AsyncMock(return_value=["MY_OPENAI_KEY"]))

    with (
        mock.patch(
            "langflow.api.v1.variable.get_flow_version_entries_by_ids",
            new_callable=mock.AsyncMock,
            return_value={flow_version_id: flow_version},
        ),
        mock.patch("langflow.api.v1.variable.get_variable_service", return_value=variable_service),
    ):
        response = await client.post(
            "api/v1/variables/detections",
            json={"flow_version_ids": [str(flow_version_id)]},
            headers=logged_in_headers,
        )

    assert response.status_code == status.HTTP_200_OK
    assert response.json() == {"variables": ["MY_OPENAI_KEY"]}


@pytest.mark.usefixtures("active_user")
async def test_detect_env_vars_endpoint__rejects_missing_nodes(client: AsyncClient, logged_in_headers):
    flow_version_id = uuid4()
    flow_version = SimpleNamespace(data={})
    variable_service = SimpleNamespace(list_variables=mock.AsyncMock(return_value=["ANY_KEY"]))

    with (
        mock.patch(
            "langflow.api.v1.variable.get_flow_version_entries_by_ids",
            new_callable=mock.AsyncMock,
            return_value={flow_version_id: flow_version},
        ),
        mock.patch("langflow.api.v1.variable.get_variable_service", return_value=variable_service),
    ):
        response = await client.post(
            "api/v1/variables/detections",
            json={"flow_version_ids": [str(flow_version_id)]},
            headers=logged_in_headers,
        )

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    assert "must be a JSON object with a 'nodes' list" in response.json()["detail"]


# --------------------------------------------------------------------------- #
# Share-aware fetch for variable PATCH/DELETE (Phase 3 authz_share)
# --------------------------------------------------------------------------- #


class _VarStubAuthz:
    """Authz stand-in that lets tests flip cross-user fetch and the enforce verdict."""

    def __init__(self, *, cross_user: bool = False, enabled: bool = False, allow: bool = True) -> None:
        self._cross_user = cross_user
        self._enabled = enabled
        self._allow = allow

    async def supports_cross_user_fetch(self) -> bool:
        return self._cross_user

    async def is_enabled(self) -> bool:
        return self._enabled

    async def enforce(self, **_kwargs) -> bool:
        return self._allow

    async def batch_enforce(self, **kwargs) -> list[bool]:
        return [self._allow] * len(kwargs.get("requests", []))

    async def invalidate_user(self, *_args, **_kwargs) -> None:
        return None

    async def invalidate_all(self, *_args, **_kwargs) -> None:
        return None


@pytest.fixture
def patch_variable_authz(monkeypatch):
    """Install a stub authz service into the modules the variable routes consult.

    Patches the share-aware fetch helper (``fetch``) and the permission guard
    (``guards``) plus the guard's settings probe, and silences audit writes so
    no background DB task is spawned.
    """
    from langflow.services.authorization import audit as authz_audit
    from langflow.services.authorization import fetch as authz_fetch
    from langflow.services.authorization import guards as authz_guards

    async def _noop_audit(**_kwargs):
        return None

    def _apply(*, cross_user: bool = False, enabled: bool = False, allow: bool = True) -> _VarStubAuthz:
        stub = _VarStubAuthz(cross_user=cross_user, enabled=enabled, allow=allow)
        for module in (authz_fetch, authz_guards):
            monkeypatch.setattr(module, "get_authorization_service", lambda s=stub: s)
        settings = SimpleNamespace(
            auth_settings=SimpleNamespace(AUTHZ_ENABLED=enabled, AUTHZ_AUDIT_ENABLED=False),
        )
        monkeypatch.setattr(authz_guards, "get_settings_service", lambda s=settings: s)
        monkeypatch.setattr(authz_audit, "audit_decision", _noop_audit)
        return stub

    return _apply


async def _create_user_and_headers(client: AsyncClient, username: str) -> dict[str, str]:
    """Create a second active user and return its bearer-auth headers."""
    from langflow.services.auth.utils import get_password_hash
    from langflow.services.database.models.user.model import User
    from langflow.services.deps import session_scope

    login_data = {"username": username, "password": "testpassword"}  # pragma: allowlist secret
    async with session_scope() as session:
        session.add(
            User(
                id=uuid4(),
                username=username,
                password=get_password_hash(login_data["password"]),
                is_active=True,
                is_superuser=False,
            )
        )
        await session.commit()
    login = await client.post("api/v1/login", data=login_data)
    assert login.status_code == status.HTTP_200_OK
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


@pytest.mark.usefixtures("active_user")
async def test_update_variable_non_owner_returns_404_under_oss(
    client: AsyncClient, generic_variable, logged_in_headers
):
    """Under OSS (no plugin), a non-owner PATCH 404s — no accidental widening."""
    saved = (await client.post("api/v1/variables/", json=generic_variable, headers=logged_in_headers)).json()
    other_headers = await _create_user_and_headers(client, f"var_other_{uuid4().hex[:8]}")

    generic_variable["id"] = saved["id"]
    generic_variable["name"] = "hijacked"
    response = await client.patch(f"api/v1/variables/{saved['id']}", json=generic_variable, headers=other_headers)

    assert response.status_code == status.HTTP_404_NOT_FOUND


@pytest.mark.usefixtures("active_user")
async def test_delete_variable_non_owner_returns_404_under_oss(
    client: AsyncClient, generic_variable, logged_in_headers
):
    """Under OSS (no plugin), a non-owner DELETE 404s and the owner's row survives."""
    saved = (await client.post("api/v1/variables/", json=generic_variable, headers=logged_in_headers)).json()
    other_headers = await _create_user_and_headers(client, f"var_other_{uuid4().hex[:8]}")

    response = await client.delete(f"api/v1/variables/{saved['id']}", headers=other_headers)
    assert response.status_code == status.HTTP_404_NOT_FOUND

    owner_vars = (await client.get("api/v1/variables/", headers=logged_in_headers)).json()
    assert any(v["id"] == saved["id"] for v in owner_vars)


@pytest.mark.usefixtures("active_user")
async def test_update_variable_cross_user_allowed_with_plugin(
    client: AsyncClient, generic_variable, logged_in_headers, patch_variable_authz
):
    """When a plugin enables cross-user fetch and allows the action, a non-owner PATCH succeeds."""
    saved = (await client.post("api/v1/variables/", json=generic_variable, headers=logged_in_headers)).json()
    delegate_headers = await _create_user_and_headers(client, f"var_delegate_{uuid4().hex[:8]}")

    patch_variable_authz(cross_user=True, enabled=True, allow=True)

    generic_variable["id"] = saved["id"]
    generic_variable["name"] = "shared_update"
    generic_variable["value"] = "shared_value"
    generic_variable["type"] = GENERIC_TYPE
    response = await client.patch(f"api/v1/variables/{saved['id']}", json=generic_variable, headers=delegate_headers)

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["name"] == "shared_update"


@pytest.mark.usefixtures("active_user")
async def test_update_shared_variable_metadata_never_returns_owner_value(
    client: AsyncClient, generic_variable, logged_in_headers, patch_variable_authz
):
    generic_variable["value"] = "owner-plaintext"
    saved = (await client.post("api/v1/variables/", json=generic_variable, headers=logged_in_headers)).json()
    delegate_headers = await _create_user_and_headers(client, f"var_metadata_{uuid4().hex[:8]}")
    patch_variable_authz(cross_user=True, enabled=True, allow=True)

    response = await client.patch(
        f"api/v1/variables/{saved['id']}",
        json={"id": saved["id"], "name": "metadata_only"},
        headers=delegate_headers,
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["value"] is None
    assert response.json()["is_owner"] is False
    assert response.json()["can_manage_shares"] is False


@pytest.mark.usefixtures("active_user")
async def test_update_variable_cross_user_denied_with_plugin(
    client: AsyncClient, generic_variable, logged_in_headers, patch_variable_authz
):
    """When the plugin denies, the non-owner PATCH is 404 (deny_to_404), not 403."""
    saved = (await client.post("api/v1/variables/", json=generic_variable, headers=logged_in_headers)).json()
    delegate_headers = await _create_user_and_headers(client, f"var_denied_{uuid4().hex[:8]}")

    patch_variable_authz(cross_user=True, enabled=True, allow=False)

    generic_variable["id"] = saved["id"]
    generic_variable["name"] = "should_not_apply"
    response = await client.patch(f"api/v1/variables/{saved['id']}", json=generic_variable, headers=delegate_headers)

    assert response.status_code == status.HTTP_404_NOT_FOUND


@pytest.mark.usefixtures("active_user")
async def test_delete_variable_cross_user_allowed_with_plugin(
    client: AsyncClient, generic_variable, logged_in_headers, patch_variable_authz
):
    """When a plugin enables cross-user fetch and allows, a non-owner DELETE removes the owner's row."""
    saved = (await client.post("api/v1/variables/", json=generic_variable, headers=logged_in_headers)).json()
    delegate_headers = await _create_user_and_headers(client, f"var_del_ok_{uuid4().hex[:8]}")

    patch_variable_authz(cross_user=True, enabled=True, allow=True)

    response = await client.delete(f"api/v1/variables/{saved['id']}", headers=delegate_headers)
    assert response.status_code == status.HTTP_204_NO_CONTENT

    # The owner-scoped delete actually removed the owner's row.
    owner_vars = (await client.get("api/v1/variables/", headers=logged_in_headers)).json()
    assert all(v["id"] != saved["id"] for v in owner_vars)


@pytest.mark.usefixtures("active_user")
async def test_delete_variable_cross_user_denied_with_plugin(
    client: AsyncClient, generic_variable, logged_in_headers, patch_variable_authz
):
    """When the plugin denies, the non-owner DELETE is 404 (deny_to_404) and the owner's row survives."""
    saved = (await client.post("api/v1/variables/", json=generic_variable, headers=logged_in_headers)).json()
    delegate_headers = await _create_user_and_headers(client, f"var_del_no_{uuid4().hex[:8]}")

    patch_variable_authz(cross_user=True, enabled=True, allow=False)

    response = await client.delete(f"api/v1/variables/{saved['id']}", headers=delegate_headers)
    assert response.status_code == status.HTTP_404_NOT_FOUND

    # The deny short-circuited before the delete — the owner's row is intact.
    owner_vars = (await client.get("api/v1/variables/", headers=logged_in_headers)).json()
    assert any(v["id"] == saved["id"] for v in owner_vars)


@pytest.mark.usefixtures("active_user")
async def test_a_provider_key_that_no_longer_decrypts_can_be_replaced(client: AsyncClient, logged_in_headers):
    """A key stored under another LANGFLOW_SECRET_KEY must not block saving a new one.

    Saving reads the provider's other settings to validate the new key; the key being replaced
    is overwritten anyway, so it is never read.
    """
    from langflow.services.database.models.variable.model import Variable
    from langflow.services.deps import session_scope
    from sqlmodel import select

    validate = "langflow.api.v1.variable.validate_model_provider_key"
    # The server may already hold one, copied from its environment at startup.
    listed = await client.get("api/v1/variables/", headers=logged_in_headers)
    variable_id = next((v["id"] for v in listed.json() if v["name"] == "OPENAI_API_KEY"), None)
    if variable_id is None:
        with mock.patch(validate):
            created = await client.post(
                "api/v1/variables/",
                json={"name": "OPENAI_API_KEY", "value": "sk-old-key", "type": CREDENTIAL_TYPE, "default_fields": []},
                headers=logged_in_headers,
            )
        assert created.status_code == status.HTTP_201_CREATED, created.text
        variable_id = created.json()["id"]

    # What a value encrypted with a different secret key looks like to this server.
    async with session_scope() as session:
        stored = (await session.exec(select(Variable).where(Variable.id == UUID(variable_id)))).one()
        stored.value = "gAAAAABnot-decryptable-with-this-secret-key"
        session.add(stored)

    with mock.patch(validate) as validated:
        replaced = await client.patch(
            f"api/v1/variables/{variable_id}",
            json={"id": variable_id, "value": "sk-new-key"},
            headers=logged_in_headers,
        )

    assert replaced.status_code == status.HTTP_200_OK, replaced.text
    validated.assert_called_once()
    assert validated.call_args.args[1]["OPENAI_API_KEY"] == "sk-new-key"
