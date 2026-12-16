"""Test Scaleway discovery and chat requests without live credentials."""

import json
from copy import deepcopy

import httpx
import pytest
from lfx_bundles.scaleway.scaleway import (
    CATALOG_FALLBACK_WARNING,
    MODELS_LOAD_FAILED,
    SCALEWAY_API_BASE,
    SCALEWAY_CATALOG_URL,
    ScalewayComponent,
)

API_KEY = "scaleway-test-key"  # pragma: allowlist secret
PROJECT_ID = "12345678-1234-1234-1234-123456789abc"


@pytest.fixture
def component():
    instance = ScalewayComponent()
    instance.set(
        api_key=API_KEY,
        project_id="",
        model_name="chat-model",
    )
    return instance


@pytest.mark.parametrize("project_id", ["", PROJECT_ID])
def test_base_url(component, project_id):
    component.set(project_id=project_id)
    expected = f"{SCALEWAY_API_BASE}/{project_id}/v1" if project_id else f"{SCALEWAY_API_BASE}/v1"
    assert component.get_base_url() == expected


def test_invalid_project_id(component):
    component.set(project_id="invalid/project")
    with pytest.raises(ValueError, match="valid UUID"):
        component.get_base_url()


def test_discovery_filters_chat_models(component, monkeypatch):
    def respond(request):
        if request.url.host == "api.scaleway.ai":
            assert request.url.path == "/v1/models"
            assert request.headers["Authorization"] == f"Bearer {API_KEY}"
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "z-chat"},
                        {"id": "embedding-model"},
                        {"id": "a-chat"},
                        {"id": "unknown-model"},
                        {"id": "a-chat"},
                    ]
                },
            )

        assert str(request.url).split("?")[0] == SCALEWAY_CATALOG_URL
        assert request.url.params["product_types"] == "generative_apis"
        assert "Authorization" not in request.headers

        products = [
            {
                "product": model,
                "properties": {"generative_apis": {"supported_apis": [endpoint]}},
            }
            for model, endpoint in [
                ("a-chat", "/v1/chat/completions"),
                ("z-chat", "/v1/chat/completions"),
                ("embedding-model", "/v1/embeddings"),
                ("unavailable-chat", "/v1/chat/completions"),
            ]
        ]
        return httpx.Response(200, json={"products": products, "total_count": len(products)})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr("lfx_bundles.scaleway.scaleway.ssrf_safe_httpx_get", client.get)
        assert component.fetch_models() == ["a-chat", "z-chat"]


def test_missing_key_skips_discovery(component, monkeypatch):
    def reject_request(*_args, **_kwargs):
        pytest.fail("Discovery must not run without credentials")

    component.set(api_key="")
    monkeypatch.setattr("lfx_bundles.scaleway.scaleway.ssrf_safe_httpx_get", reject_request)
    assert component.fetch_models() == []


@pytest.mark.parametrize("status", [401, 403, 500])
def test_failed_refresh_preserves_selection(component, monkeypatch, status):
    config = {
        "model_name": {
            "value": "chat-model",
            "options": ["chat-model"],
        }
    }
    original = deepcopy(config)

    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(status, request=request))) as client:
        monkeypatch.setattr("lfx_bundles.scaleway.scaleway.ssrf_safe_httpx_get", client.get)
        result = component.update_build_config(config, "chat-model", "model_name")

    assert result["model_name"]["value"] == original["model_name"]["value"]
    assert result["model_name"]["options"] == original["model_name"]["options"]
    assert MODELS_LOAD_FAILED in result["model_name"]["info"]


def test_build_requires_key(component):
    component.set(api_key="")
    with pytest.raises(ValueError, match="API key is required"):
        component.build_model()


@pytest.mark.parametrize("model_name", ["", "Loading...", MODELS_LOAD_FAILED])
def test_build_requires_model(component, model_name):
    component.set(model_name=model_name)
    with pytest.raises(ValueError, match="Please select a model"):
        component.build_model()


@pytest.mark.parametrize("project_id", ["", PROJECT_ID])
@pytest.mark.parametrize(
    ("temperature", "max_tokens"),
    [(0.0, 128), (0.7, None), (1.2, 256), (0.7, 0)],
)
@pytest.mark.asyncio
async def test_chat_request(component, monkeypatch, project_id, temperature, max_tokens):
    component.set(
        project_id=project_id,
        temperature=temperature,
        max_tokens=max_tokens,
    )

    def respond(request):
        assert request.url == f"{component.get_base_url()}/chat/completions"
        assert request.headers["Authorization"] == f"Bearer {API_KEY}"

        payload = json.loads(request.content)
        assert payload["model"] == "chat-model"
        assert payload["temperature"] == temperature

        token_limit = payload.get("max_completion_tokens", payload.get("max_tokens"))
        assert token_limit == (max_tokens or None)
        assert payload["messages"] == [{"role": "user", "content": "Hello"}]

        return httpx.Response(
            200,
            request=request,
            json={
                "id": "test-completion",
                "object": "chat.completion",
                "created": 0,
                "model": "chat-model",
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": "Hi",
                        },
                        "finish_reason": "stop",
                    }
                ],
            },
        )

    from lfx_bundles.scaleway import scaleway

    def protected_clients(url):
        assert url == component.get_base_url()
        return {
            "http_client": client,
            "http_async_client": async_client,
        }

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as async_client:
            monkeypatch.setattr(
                scaleway,
                "ssrf_protected_strict_openai_clients_for_url",
                protected_clients,
            )
            model = component.build_model()
            assert model.invoke("Hello").content == "Hi"
            response = await model.ainvoke("Hello")
            assert response.content == "Hi"


def test_catalog_failure_falls_back_to_available_models(component, monkeypatch):
    def respond(request):
        if request.url.host == "api.scaleway.ai":
            return httpx.Response(200, json={"data": [{"id": "chat-model"}]})
        return httpx.Response(503)

    config = {
        "model_name": {
            "value": "chat-model",
            "options": ["chat-model"],
        }
    }

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr("lfx_bundles.scaleway.scaleway.ssrf_safe_httpx_get", client.get)
        result = component.update_build_config(config, "chat-model", "model_name")

    assert result["model_name"]["value"] == "chat-model"
    assert result["model_name"]["options"] == ["chat-model"]
    assert result["model_name"]["info"] == CATALOG_FALLBACK_WARNING


@pytest.mark.parametrize("host", ["api.scaleway.ai", "api.scaleway.com"])
def test_discovery_timeout(component, monkeypatch, host):
    def respond(request):
        if request.url.host == host:
            msg = "Request timed out"
            raise httpx.ReadTimeout(msg, request=request)

        return httpx.Response(200, json={"data": [{"id": "chat-model"}]})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr("lfx_bundles.scaleway.scaleway.ssrf_safe_httpx_get", client.get)
        expected = [] if host == "api.scaleway.ai" else ["chat-model"]
        assert component.fetch_models() == expected


def test_refresh_recovers_after_failure(component, monkeypatch):
    def respond(request):
        if request.url.host == "api.scaleway.ai":
            return httpx.Response(200, json={"data": [{"id": "chat-model"}]})

        return httpx.Response(
            200,
            json={
                "total_count": 1,
                "products": [
                    {
                        "product": "chat-model",
                        "properties": {"generative_apis": {"supported_apis": ["/v1/chat/completions"]}},
                    }
                ],
            },
        )

    config = {
        "model_name": {
            "value": "chat-model",
            "options": ["chat-model"],
            "info": MODELS_LOAD_FAILED,
        }
    }

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr("lfx_bundles.scaleway.scaleway.ssrf_safe_httpx_get", client.get)
        result = component.update_build_config(config, "chat-model", "model_name")

    assert result["model_name"]["value"] == "chat-model"
    assert result["model_name"]["options"] == ["chat-model"]
    assert result["model_name"]["info"] == ""


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        {"data": None},
        {"data": [None]},
        {"data": [{"id": []}]},
    ],
)
def test_malformed_models_response(component, monkeypatch, payload):
    def respond(request):
        if request.url.host == "api.scaleway.ai":
            return httpx.Response(200, content=json.dumps(payload))

        return httpx.Response(
            200,
            json={
                "total_count": 1,
                "products": [
                    {
                        "product": "chat-model",
                        "properties": {"generative_apis": {"supported_apis": ["/v1/chat/completions"]}},
                    }
                ],
            },
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr("lfx_bundles.scaleway.scaleway.ssrf_safe_httpx_get", client.get)
        assert component.fetch_models() == []


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        {"products": None},
        {"products": [None]},
        {"products": [{"product": "chat-model", "properties": None}]},
    ],
)
def test_malformed_catalog_response(component, monkeypatch, payload):
    def respond(request):
        if request.url.host == "api.scaleway.ai":
            return httpx.Response(200, json={"data": [{"id": "chat-model"}]})

        return httpx.Response(200, content=json.dumps(payload))

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr("lfx_bundles.scaleway.scaleway.ssrf_safe_httpx_get", client.get)
        assert component.fetch_models() == ["chat-model"]


def test_discovery_ssrf_blocked(component, monkeypatch):
    from lfx.utils.ssrf_protection import SSRFProtectionError

    def reject_request(*_args, **_kwargs):
        msg = "Blocked destination"
        raise SSRFProtectionError(msg)

    monkeypatch.setattr(
        "lfx_bundles.scaleway.scaleway.ssrf_safe_httpx_get",
        reject_request,
    )

    assert component.fetch_models() == []


def test_inference_ssrf_blocked(component, monkeypatch):
    from lfx.utils.ssrf_protection import SSRFProtectionError

    def reject_clients(_url):
        msg = "Blocked destination"
        raise SSRFProtectionError(msg)

    monkeypatch.setattr(
        "lfx_bundles.scaleway.scaleway.ssrf_protected_strict_openai_clients_for_url",
        reject_clients,
    )

    with pytest.raises(SSRFProtectionError, match="Blocked destination"):
        component.build_model()


def test_catalog_pagination(component, monkeypatch):
    pages = []

    def respond(request):
        if request.url.host == "api.scaleway.ai":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "chat-a"},
                        {"id": "chat-b"},
                        {"id": "embedding-model"},
                    ]
                },
            )

        page = int(request.url.params["page"])
        pages.append(page)

        assert request.url.params["page_size"] == "100"
        assert "Authorization" not in request.headers

        entries = {
            1: [
                ("chat-a", "/v1/chat/completions"),
                ("embedding-model", "/v1/embeddings"),
            ],
            2: [
                ("chat-a", "/v1/chat/completions"),
                ("chat-b", "/v1/chat/completions"),
            ],
        }

        products = [
            {
                "product": model,
                "properties": {"generative_apis": {"supported_apis": [endpoint]}},
            }
            for model, endpoint in entries[page]
        ]

        return httpx.Response(
            200,
            json={"products": products, "total_count": 4},
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr(
            "lfx_bundles.scaleway.scaleway.ssrf_safe_httpx_get",
            client.get,
        )
        assert component.fetch_models() == ["chat-a", "chat-b"]

    assert pages == [1, 2]


@pytest.mark.parametrize("failure", ["http", "incomplete", "limit"])
def test_catalog_fallback(component, monkeypatch, failure):
    from lfx_bundles.scaleway import scaleway

    monkeypatch.setattr(scaleway, "CATALOG_MAX_PAGES", 2)
    pages = []

    def respond(request):
        if request.url.host == "api.scaleway.ai":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "chat-b"},
                        {"id": "chat-a"},
                        {"id": "chat-a"},
                    ]
                },
            )

        pages.append(int(request.url.params["page"]))

        if failure == "http":
            return httpx.Response(503)

        products = (
            []
            if failure == "incomplete"
            else [
                {
                    "product": "chat-a",
                    "properties": {"generative_apis": {"supported_apis": ["/v1/chat/completions"]}},
                }
            ]
        )

        return httpx.Response(
            200,
            json={"products": products, "total_count": 500},
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr(scaleway, "ssrf_safe_httpx_get", client.get)
        assert component.fetch_models() == ["chat-a", "chat-b"]

    assert pages == ([1, 2] if failure == "limit" else [1])


@pytest.mark.parametrize(
    "field_name",
    ["project_id", "api_key", "temperature", "max_tokens"],
)
def test_configuration_changes_do_not_trigger_discovery(component, monkeypatch, field_name):
    def reject_request(*_args, **_kwargs):
        pytest.fail("Configuration changes must not trigger discovery")

    monkeypatch.setattr(
        "lfx_bundles.scaleway.scaleway.ssrf_safe_httpx_get",
        reject_request,
    )

    config = {
        "model_name": {
            "value": "chat-model",
            "options": ["chat-model"],
        }
    }

    original = deepcopy(config)

    assert component.update_build_config(config, "partial-value", field_name) == original
