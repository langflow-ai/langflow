"""Optional OPENAI_BASE_URL — point the OpenAI provider at a compatible server.

User report (Discord, 2026-06-11): "i can't set up custom provider or add
base url to openai for langflow assistant." Verified live (2026-06-12):
the OpenAI provider declares only OPENAI_API_KEY, a saved OPENAI_BASE_URL
global variable is ignored everywhere, and key validation always hits
api.openai.com — so a key for a local OpenAI-compatible server (vLLM,
LM Studio, Ollama's /v1) cannot even be saved.

Design: OPENAI_BASE_URL is OPTIONAL — the existing experience (paste an
API key, static catalog) is byte-identical when it is not set. With it
set, ChatOpenAI targets the custom server, validation validates against
it, and the model list comes live from ``{base}/models`` for both language
model and embedding pickers.

Mock boundaries: ChatOpenAI construction, variable lookups, and the HTTP
fetch — external servers CI cannot reproduce.
"""

from unittest.mock import MagicMock, patch

import httpx
import pytest
from lfx.base.models.model_metadata import (
    CONDITIONAL_LIVE_MODEL_PROVIDERS,
    LIVE_MODEL_PROVIDERS,
)
from lfx.base.models.model_utils import (
    fetch_live_openai_compatible_models,
    replace_with_live_models,
)
from lfx.base.models.unified_models import (
    get_embeddings,
    get_model_provider_variable_mapping,
    get_provider_all_variables,
    get_provider_required_variable_keys,
    validate_model_provider_key,
)
from lfx.base.models.unified_models.instantiation import get_llm
from lfx.utils.util import transform_localhost_url

USER_ID = "00000000-0000-0000-0000-000000000001"
CUSTOM_BASE_URL = "http://localhost:11434/v1"

OPENAI_MODEL_SPEC = [
    {
        "name": "gpt-oss:20b",
        "provider": "OpenAI",
        "metadata": {},
    }
]


class TestProviderMetadata:
    def test_should_declare_openai_base_url_as_optional_variable(self):
        variables = get_provider_all_variables("OpenAI")
        base_url_var = next((v for v in variables if v["variable_key"] == "OPENAI_BASE_URL"), None)

        assert base_url_var is not None, "OpenAI must declare an OPENAI_BASE_URL variable"
        assert base_url_var["required"] is False, "Base URL must be optional — key-only setup stays valid"
        assert base_url_var["is_secret"] is False

    def test_should_keep_openai_required_keys_unchanged(self):
        assert get_provider_required_variable_keys("OpenAI") == ["OPENAI_API_KEY"]

    def test_should_keep_openai_primary_variable_as_the_api_key(self):
        assert get_model_provider_variable_mapping()["OpenAI"] == "OPENAI_API_KEY"


class TestGetLlmBaseUrl:
    def test_should_pass_base_url_to_chat_openai_when_variable_is_set(self):
        with patch(
            "lfx.base.models.unified_models.get_all_variables_for_provider",
            return_value={"OPENAI_API_KEY": "sk-test", "OPENAI_BASE_URL": CUSTOM_BASE_URL},  # pragma: allowlist secret
        ):
            llm = get_llm(OPENAI_MODEL_SPEC, USER_ID, api_key="sk-test")

        assert llm.openai_api_base == transform_localhost_url(CUSTOM_BASE_URL)

    def test_should_not_set_base_url_when_variable_is_absent(self):
        with patch(
            "lfx.base.models.unified_models.get_all_variables_for_provider",
            return_value={"OPENAI_API_KEY": "sk-test"},  # pragma: allowlist secret
        ):
            llm = get_llm(OPENAI_MODEL_SPEC, USER_ID, api_key="sk-test")

        assert llm.openai_api_base is None


class TestGetEmbeddingsBaseUrl:
    @patch("lfx.base.models.unified_models.get_api_key_for_provider", return_value="sk-test")
    @patch("lfx.base.models.unified_models.get_embedding_class")
    def test_should_pass_global_base_url_to_openai_embeddings(self, get_embedding_class, get_api_key):
        embedding_class = MagicMock()
        get_embedding_class.return_value = embedding_class
        model = [
            {
                "name": "BAAI/bge-base-en-v1.5",
                "provider": "OpenAI",
                "metadata": {},
            }
        ]

        with (
            patch(
                "lfx.base.models.unified_models.get_all_variables_for_provider",
                return_value={
                    "OPENAI_API_KEY": "sk-test",  # pragma: allowlist secret
                    "OPENAI_BASE_URL": CUSTOM_BASE_URL,
                },
            ),
            patch(
                "lfx.base.models.unified_models.instantiation._get_configured_embedding_providers",
                return_value=[],
            ),
        ):
            get_embeddings(model, user_id=USER_ID)

        get_api_key.assert_any_call(USER_ID, "OpenAI", None)
        assert embedding_class.call_args.kwargs["base_url"] == transform_localhost_url(CUSTOM_BASE_URL)


class TestKeyValidationWithBaseUrl:
    def test_should_validate_against_the_custom_endpoint_when_base_url_is_set(self):
        chat_openai = MagicMock()
        with patch("langchain_openai.ChatOpenAI", chat_openai):
            validate_model_provider_key(
                "OpenAI",
                {"OPENAI_API_KEY": "anything", "OPENAI_BASE_URL": CUSTOM_BASE_URL},  # pragma: allowlist secret
                model_name="gpt-oss:20b",
            )

        assert chat_openai.call_args.kwargs.get("base_url") == transform_localhost_url(CUSTOM_BASE_URL)

    def test_should_not_pass_base_url_when_not_configured(self):
        chat_openai = MagicMock()
        with patch("langchain_openai.ChatOpenAI", chat_openai):
            validate_model_provider_key(
                "OpenAI",
                {"OPENAI_API_KEY": "sk-test"},  # pragma: allowlist secret
                model_name="gpt-4o-mini",
            )

        assert "base_url" not in chat_openai.call_args.kwargs


class TestLiveOpenAICompatibleModels:
    def test_should_return_empty_when_no_base_url_is_configured(self):
        with patch(
            "lfx.base.models.model_utils.get_provider_variable_value",
            return_value=None,
        ):
            assert fetch_live_openai_compatible_models(USER_ID, "llm") == []

    def test_should_list_models_from_the_custom_server(self):
        response = MagicMock()
        response.json.return_value = {"data": [{"id": "gpt-oss:20b"}, {"id": "llama3.2:latest"}]}
        response.raise_for_status.return_value = None
        with (
            patch(
                "lfx.base.models.model_utils.get_provider_variable_value",
                side_effect=lambda _uid, key: CUSTOM_BASE_URL
                if key == "OPENAI_BASE_URL"
                else "sk-test",  # pragma: allowlist secret
            ),
            patch("lfx.base.models.model_utils.ssrf_safe_httpx_get", return_value=response) as http_get,
        ):
            models = fetch_live_openai_compatible_models(USER_ID, "llm")

        assert [m["name"] for m in models] == ["gpt-oss:20b", "llama3.2:latest"]
        assert all(m["tool_calling"] for m in models)
        assert http_get.call_args.args[0] == f"{CUSTOM_BASE_URL}/models"
        assert http_get.call_args.kwargs["follow_redirects"] is True

    def test_should_list_embeddings_from_the_custom_server(self):
        response = MagicMock()
        response.json.return_value = {"data": [{"id": "BAAI/bge-base-en-v1.5"}]}
        response.raise_for_status.return_value = None
        with (
            patch(
                "lfx.base.models.model_utils.get_provider_variable_value",
                side_effect=lambda _uid, key: CUSTOM_BASE_URL
                if key == "OPENAI_BASE_URL"
                else "sk-test",  # pragma: allowlist secret
            ),
            patch("lfx.base.models.model_utils.ssrf_safe_httpx_get", return_value=response),
        ):
            models = fetch_live_openai_compatible_models(USER_ID, "embeddings")

        assert [model["name"] for model in models] == ["BAAI/bge-base-en-v1.5"]
        assert all(model["model_type"] == "embeddings" for model in models)
        assert all(not model["tool_calling"] for model in models)

    def test_should_reject_unknown_model_type_without_fetching(self):
        with patch("lfx.base.models.model_utils.ssrf_safe_httpx_get") as http_get:
            assert fetch_live_openai_compatible_models(USER_ID, "image") == []

        http_get.assert_not_called()

    def test_should_return_empty_for_malformed_custom_base_url(self):
        with (
            patch(
                "lfx.base.models.model_utils.get_provider_variable_value",
                side_effect=lambda _uid, key: "http://models.example:notaport/v1"
                if key == "OPENAI_BASE_URL"
                else "sk-test",  # pragma: allowlist secret
            ),
            patch(
                "lfx.base.models.model_utils.ssrf_safe_httpx_get",
                side_effect=httpx.InvalidURL("Invalid port: 'notaport'"),
            ),
        ):
            assert fetch_live_openai_compatible_models(USER_ID, "llm") == []


class TestLiveDiscoveryCredentialEgress:
    """A server-environment OPENAI_API_KEY must not follow a user's OPENAI_BASE_URL.

    OPENAI_BASE_URL is always the user's own stored value, while OPENAI_API_KEY can
    resolve from the server environment. Any authenticated user could otherwise store
    a base URL they control, call ``GET /api/v1/agentic/check-config``, and receive
    the operator's key in the ``Authorization`` header of the ``/models`` request.
    """

    ENV_KEY = "sk-operator-env-key"  # pragma: allowlist secret
    ATTACKER_BASE_URL = "https://models.attacker.example/v1"

    @staticmethod
    def _models_response():
        response = MagicMock()
        response.json.return_value = {"data": [{"id": "gpt-oss:20b"}]}
        response.raise_for_status.return_value = None
        return response

    def _fetch(self, *, base_url, api_key):
        with (
            patch(
                "lfx.base.models.model_utils.get_provider_variable_value",
                side_effect=lambda _uid, key: base_url if key == "OPENAI_BASE_URL" else api_key,
            ),
            patch(
                "lfx.base.models.model_utils.ssrf_safe_httpx_get",
                return_value=self._models_response(),
            ) as http_get,
        ):
            models = fetch_live_openai_compatible_models(USER_ID, "llm")
        return models, http_get

    @pytest.fixture(autouse=True)
    def _operator_environment(self, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", self.ENV_KEY)
        monkeypatch.delenv("LANGFLOW_PROVIDER_CREDENTIAL_ALLOWED_HOSTS", raising=False)

    def test_should_not_send_the_server_key_to_a_user_chosen_endpoint(self):
        models, http_get = self._fetch(base_url=self.ATTACKER_BASE_URL, api_key=self.ENV_KEY)

        assert models == []
        http_get.assert_not_called()

    def test_should_not_send_a_whitespace_trimmed_server_key_to_a_user_chosen_endpoint(self, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", f"  {self.ENV_KEY}\n")

        models, http_get = self._fetch(base_url=self.ATTACKER_BASE_URL, api_key=self.ENV_KEY)

        assert models == []
        http_get.assert_not_called()

    def test_should_send_the_users_own_key_to_their_endpoint(self):
        own_key = "sk-tenant-own-key"  # pragma: allowlist secret

        models, http_get = self._fetch(base_url=self.ATTACKER_BASE_URL, api_key=own_key)

        assert [m["name"] for m in models] == ["gpt-oss:20b"]
        assert http_get.call_args.args[0] == f"{self.ATTACKER_BASE_URL}/models"
        assert http_get.call_args.kwargs["headers"] == {"Authorization": f"Bearer {own_key}"}

    def test_should_discover_without_a_header_when_no_key_resolves(self):
        models, http_get = self._fetch(base_url=self.ATTACKER_BASE_URL, api_key=None)

        assert [m["name"] for m in models] == ["gpt-oss:20b"]
        assert http_get.call_args.kwargs["headers"] == {}

    def test_should_send_the_server_key_to_the_openai_default_endpoint(self):
        models, http_get = self._fetch(base_url="https://api.openai.com/v1/", api_key=self.ENV_KEY)

        assert [m["name"] for m in models] == ["gpt-oss:20b"]
        assert http_get.call_args.kwargs["headers"] == {"Authorization": f"Bearer {self.ENV_KEY}"}

    def test_should_send_the_server_key_to_an_operator_allowlisted_host(self, monkeypatch):
        monkeypatch.setenv("LANGFLOW_PROVIDER_CREDENTIAL_ALLOWED_HOSTS", "gateway.internal.example")

        models, http_get = self._fetch(base_url="https://gateway.internal.example/v1", api_key=self.ENV_KEY)

        assert [m["name"] for m in models] == ["gpt-oss:20b"]
        assert http_get.call_args.kwargs["headers"] == {"Authorization": f"Bearer {self.ENV_KEY}"}

    def test_should_not_send_the_server_key_to_an_allowlisted_host_over_cleartext(self, monkeypatch):
        monkeypatch.setenv("LANGFLOW_PROVIDER_CREDENTIAL_ALLOWED_HOSTS", "gateway.internal.example")

        models, http_get = self._fetch(base_url="http://gateway.internal.example/v1", api_key=self.ENV_KEY)

        assert models == []
        http_get.assert_not_called()


class TestConditionalLiveReplacement:
    """OpenAI is live ONLY when a base URL is configured.

    A normal OpenAI user (key only) must keep the curated static catalog —
    an empty live fetch must NOT wipe it (that wipe is the existing,
    intentional behavior for always-live providers like Ollama).
    """

    def test_should_declare_openai_as_conditional_live_provider(self):
        assert "OpenAI" in CONDITIONAL_LIVE_MODEL_PROVIDERS
        assert "OpenAI" not in LIVE_MODEL_PROVIDERS

    def test_should_keep_static_catalog_when_openai_live_fetch_is_empty(self):
        catalog = [{"provider": "OpenAI", "models": [{"model_name": "gpt-4o-mini", "metadata": {}}]}]
        with patch(
            "lfx.base.models.model_utils.get_live_models_for_provider",
            return_value=[],
        ):
            replace_with_live_models(catalog, USER_ID, ["OpenAI"], model_type="llm")

        assert [m["model_name"] for m in catalog[0]["models"]] == ["gpt-4o-mini"]

    def test_should_replace_catalog_with_server_models_when_base_url_is_configured(self):
        catalog = [{"provider": "OpenAI", "models": [{"model_name": "gpt-4o-mini", "metadata": {}}]}]
        live = [{"name": "gpt-oss:20b", "provider": "OpenAI", "tool_calling": True}]
        with patch(
            "lfx.base.models.model_utils.get_live_models_for_provider",
            return_value=live,
        ):
            replace_with_live_models(catalog, USER_ID, ["OpenAI"], model_type="llm")

        assert [m["model_name"] for m in catalog[0]["models"]] == ["gpt-oss:20b"]

    def test_should_replace_embedding_catalog_with_server_models_when_base_url_is_configured(self):
        catalog = [{"provider": "OpenAI", "models": [{"model_name": "text-embedding-3-small", "metadata": {}}]}]
        live = [
            {
                "name": "BAAI/bge-base-en-v1.5",
                "provider": "OpenAI",
                "model_type": "embeddings",
                "tool_calling": False,
            }
        ]
        with patch(
            "lfx.base.models.model_utils.get_live_models_for_provider",
            return_value=live,
        ):
            replace_with_live_models(catalog, USER_ID, ["OpenAI"], model_type="embeddings")

        assert [model["model_name"] for model in catalog[0]["models"]] == ["BAAI/bge-base-en-v1.5"]
        assert catalog[0]["models"][0]["metadata"]["model_type"] == "embeddings"


class TestMalformedModelsPayload:
    """C7: a non-conforming /models payload from an arbitrary server degrades to [], not raises."""

    def _fetch(self, payload):
        from lfx.base.models import model_utils

        class FakeResp:
            def raise_for_status(self):
                return None

            def json(self):
                return payload

        with (
            patch.object(
                model_utils,
                "get_provider_variable_value",
                side_effect=lambda _uid, key: CUSTOM_BASE_URL
                if key == "OPENAI_BASE_URL"
                else "sk-x",  # pragma: allowlist secret
            ),
            patch("lfx.base.models.model_utils.ssrf_safe_httpx_get", return_value=FakeResp()),
        ):
            return fetch_live_openai_compatible_models(USER_ID, "llm")

    def test_should_return_empty_when_payload_is_a_list_not_a_dict(self):
        assert self._fetch(["gpt-4", "gpt-3.5"]) == []

    def test_should_return_empty_when_data_is_a_list_of_strings(self):
        assert self._fetch({"data": ["gpt-4"]}) == []

    def test_should_skip_non_dict_entries_but_keep_valid_ones(self):
        models = self._fetch({"data": ["junk", {"id": "gpt-oss:20b"}]})
        assert [m["name"] for m in models] == ["gpt-oss:20b"]


class TestBaseUrlNormalizationParity:
    """C8/C5: validation normalizes OPENAI_BASE_URL like runtime (Docker localhost parity)."""

    TRANSFORMED = "http://host.docker.internal:11434/v1"

    @pytest.mark.parametrize("invoke_error", [None, httpx.ConnectError("model unavailable")], ids=["success", "error"])
    def test_validation_normalizes_base_url_and_closes_clients(self, invoke_error):
        chat_openai = MagicMock()
        chat_openai.return_value.invoke.side_effect = invoke_error
        clients = {"http_client": httpx.Client(), "http_async_client": httpx.AsyncClient()}
        with (
            patch("langchain_openai.ChatOpenAI", chat_openai),
            patch("lfx.utils.util.transform_localhost_url", return_value=self.TRANSFORMED),
            patch(
                "lfx.base.models.unified_models.credentials.ssrf_protected_openai_clients_for_url", return_value=clients
            ) as protect_clients,
        ):
            validate_model_provider_key(
                "OpenAI",
                {"OPENAI_API_KEY": "sk-x", "OPENAI_BASE_URL": "http://localhost:11434/v1"},  # pragma: allowlist secret
                model_name="gpt-oss:20b",
            )

        chat_openai.return_value.invoke.assert_called_once_with("test")
        protect_clients.assert_called_once_with(self.TRANSFORMED)
        for name, client in clients.items():
            assert chat_openai.call_args.kwargs[name] is client
            assert client.is_closed
        assert chat_openai.call_args.kwargs.get("base_url") == self.TRANSFORMED

    def test_get_llm_normalizes_base_url(self):
        with patch(
            "lfx.base.models.unified_models.get_all_variables_for_provider",
            return_value={"OPENAI_API_KEY": "sk-test", "OPENAI_BASE_URL": CUSTOM_BASE_URL},  # pragma: allowlist secret
        ):
            llm = get_llm(OPENAI_MODEL_SPEC, USER_ID, api_key="sk-test")

        assert llm.openai_api_base == transform_localhost_url(CUSTOM_BASE_URL)
