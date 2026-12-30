"""Exercise Protoface discovery and the shared chat client without live credentials."""

import json
import shutil
from contextlib import asynccontextmanager
from copy import deepcopy
from importlib.metadata import EntryPoint
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from langchain_openai import ChatOpenAI
from lfx.components.input_output import ChatInput, ChatOutput
from lfx.custom.utils import update_component_build_config
from lfx.extension.loader import load_lfx_bundles_extensions
from lfx.graph import Graph
from lfx.interface.initialize import loading
from lfx_bundles.protoface.protoface import (
    DEFAULT_MODELS,
    MODELS_LOAD_FAILED,
    PROTOFACE_API_BASE,
    ProtofaceModelComponent,
)

API_KEY = "protoface-test-key"  # pragma: allowlist secret


@pytest.fixture
def component(monkeypatch):
    def no_network(_request):
        message = "A mocked Protoface test must not make an external request."
        raise AssertionError(message)

    def build_client(**kwargs):
        # Explicit clients keep the transport boundary stable across OpenAI SDK versions.
        return ChatOpenAI(
            http_client=httpx.Client(transport=httpx.MockTransport(no_network)),
            http_async_client=httpx.AsyncClient(transport=httpx.MockTransport(no_network)),
            **kwargs,
        )

    monkeypatch.setattr("lfx_bundles.protoface.protoface.ChatOpenAI", build_client)
    instance = ProtofaceModelComponent()
    instance.set(
        api_key=API_KEY,
        model_name=DEFAULT_MODELS[0],
        temperature=0.7,
        max_tokens=64,
        reasoning_effort="none",
        model_kwargs={},
        stream=False,
    )
    return instance


@pytest.fixture
def build_config():
    return {"model_name": {"value": "saved/model", "options": ["saved/model"], "tooltips": {"saved/model": "Saved"}}}


def test_discovery_uses_new_key_and_exact_model_ids(component, build_config, monkeypatch):
    def respond(request):
        assert request.url == f"{PROTOFACE_API_BASE}/models"
        assert request.headers["Authorization"] == "Bearer new-test-key"
        return httpx.Response(
            200,
            json={
                "data": [
                    {"id": DEFAULT_MODELS[0], "context_length": 1048576},
                    {"id": DEFAULT_MODELS[0]},
                    {"id": DEFAULT_MODELS[1], "context_length": 1048576},
                    {"id": ""},
                    {"id": None},
                    {"id": 42},
                    "invalid",
                ]
            },
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr("lfx_bundles.protoface.protoface.httpx.get", client.get)
        result = component.update_build_config(build_config, "new-test-key", "api_key")

    assert result["model_name"]["options"] == ["saved/model", *DEFAULT_MODELS[:2]]
    assert result["model_name"]["value"] == "saved/model"
    assert result["model_name"]["tooltips"][DEFAULT_MODELS[0]] == "1,048,576 context tokens"
    assert result["model_name"]["tooltips"][DEFAULT_MODELS[1]] == "1,048,576 context tokens"
    assert component.api_key == API_KEY


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["database", "environment"])
async def test_refresh_uses_hydrated_variable_key(component, build_config, monkeypatch, source):
    variable_name = "PROTOFACE_API_KEY"

    @asynccontextmanager
    async def session_scope():
        yield object()

    async def get_variable(_self, *, name, field, session):
        assert name == variable_name
        assert field == "api_key"
        assert session is not None
        return API_KEY if source == "database" else None

    def respond(request):
        assert request.headers["Authorization"] == f"Bearer {API_KEY}"
        return httpx.Response(200, json={"data": [{"id": DEFAULT_MODELS[0]}]})

    monkeypatch.setattr(loading, "session_scope", session_scope)
    monkeypatch.setattr(
        loading, "get_settings_service", lambda: SimpleNamespace(settings=SimpleNamespace(use_noop_database=False))
    )
    monkeypatch.setattr(ProtofaceModelComponent, "get_variable", get_variable)
    if source == "environment":
        monkeypatch.setenv(variable_name, API_KEY)
    params = await loading.update_params_with_load_from_db_fields(
        component, {"api_key": variable_name}, ["api_key"], fallback_to_env_vars=True
    )
    component.set_attributes(params)
    build_config["api_key"] = {"value": variable_name, "load_from_db": True}
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr("lfx_bundles.protoface.protoface.httpx.get", client.get)
        result = await update_component_build_config(component, build_config, variable_name, "api_key")

    assert DEFAULT_MODELS[0] in result["model_name"]["options"]
    assert result["api_key"]["value"] == variable_name
    assert component.api_key == API_KEY


@pytest.mark.parametrize("failure", [401, 503, "timeout", "empty", "invalid-json", "invalid-data"])
def test_failed_refresh_preserves_selection(component, build_config, monkeypatch, failure):
    def respond(request):
        if failure == "timeout":
            message = "Timed out"
            raise httpx.ReadTimeout(message, request=request)
        if failure == "invalid-json":
            return httpx.Response(200, text="not json")
        if failure == "invalid-data":
            return httpx.Response(200, json={"data": {"id": "wrong"}})
        return httpx.Response(failure if isinstance(failure, int) else 200, json={"data": []})

    original = deepcopy(build_config["model_name"])
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr("lfx_bundles.protoface.protoface.httpx.get", client.get)
        result = component.update_build_config(build_config, DEFAULT_MODELS[0], "model_name")

    for field in ("value", "options", "tooltips"):
        assert result["model_name"][field] == original[field]
    assert result["model_name"]["info"] == MODELS_LOAD_FAILED


def test_chat_uses_protoface_credentials_and_generation_settings(component, monkeypatch):
    def send(_client, request, **_kwargs):
        assert request.url == f"{PROTOFACE_API_BASE}/chat/completions"
        assert request.headers["Authorization"] == f"Bearer {API_KEY}"
        payload = json.loads(request.content)
        assert payload["model"] == DEFAULT_MODELS[0]
        assert payload["max_completion_tokens"] == 64
        assert payload["temperature"] == 0
        assert payload["reasoning_effort"] == "none"
        assert payload["messages"] == [{"role": "user", "content": "Hello"}]
        return httpx.Response(
            200,
            request=request,
            json={
                "id": "test-completion",
                "object": "chat.completion",
                "created": 0,
                "model": DEFAULT_MODELS[0],
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "Hi"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 1, "total_tokens": 13},
            },
        )

    component.set(temperature=0)
    monkeypatch.setattr(httpx.Client, "send", send)
    message = component.build_model().invoke("Hello")
    assert message.content == "Hi"
    assert message.usage_metadata["input_tokens"] == 12


def test_stream_preserves_text_and_usage(component, monkeypatch):
    def send(_client, request, **_kwargs):
        payload = json.loads(request.content)
        assert payload["stream"] is True
        assert payload["stream_options"]["include_usage"] is True
        chunk = {
            "id": "test-stream",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": DEFAULT_MODELS[0],
            "choices": [{"index": 0, "delta": {"content": "Hi"}, "finish_reason": None}],
        }
        usage = {**chunk, "choices": [], "usage": {"prompt_tokens": 12, "completion_tokens": 1, "total_tokens": 13}}
        body = f"data: {json.dumps(chunk)}\n\ndata: {json.dumps(usage)}\n\ndata: [DONE]\n\n"
        return httpx.Response(200, request=request, text=body, headers={"Content-Type": "text/event-stream"})

    component.set(stream=True)
    monkeypatch.setattr(httpx.Client, "send", send)
    chunks = list(component.build_model().stream("Hello"))
    assert "".join(chunk.content for chunk in chunks) == "Hi"
    assert next(chunk.usage_metadata for chunk in chunks if chunk.usage_metadata)["input_tokens"] == 12


def test_build_rejects_missing_key(component):
    component.set(api_key="")
    with pytest.raises(ValueError, match="Protoface API key is required"):
        component.build_model()


def test_build_rejects_missing_model(component):
    component.set(model_name="")
    with pytest.raises(ValueError, match="Please select a Protoface model"):
        component.build_model()


@pytest.mark.asyncio
async def test_chat_input_to_protoface_to_chat_output(component, monkeypatch):
    async def send(_client, request, **_kwargs):
        assert request.url == f"{PROTOFACE_API_BASE}/chat/completions"
        assert request.headers["Authorization"] == f"Bearer {API_KEY}"
        payload = json.loads(request.content)
        assert payload["messages"] == [{"role": "user", "content": "Hello"}]
        return httpx.Response(
            200,
            request=request,
            json={
                "id": "test-flow",
                "object": "chat.completion",
                "created": 0,
                "model": DEFAULT_MODELS[0],
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "Hi"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 1, "total_tokens": 13},
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    chat = ChatInput(_id="chat")
    component.set(input_value=chat.message_response)
    output = ChatOutput(_id="output").set(input_value=component.text_response)
    graph = Graph(start=chat, end=output)
    result = await graph.arun(inputs=[{"input_value": "Hello"}])
    assert result[0].outputs[0].results["message"].data["text"] == "Hi"


def test_bundle_loader_discovers_protoface_component(tmp_path, monkeypatch):
    package = tmp_path / "protoface_test_bundles"
    package.mkdir()
    (package / "__init__.py").write_text("")
    source = Path(__file__).parent.parent / "src/lfx_bundles/protoface"
    shutil.copytree(source, package / "protoface", ignore=shutil.ignore_patterns("__pycache__"))
    monkeypatch.syspath_prepend(str(tmp_path))
    entry = EntryPoint(name="protoface_test_bundles", value="protoface_test_bundles", group="lfx.bundles")
    results = load_lfx_bundles_extensions(entry_points=[entry])
    result = next(result for result in results if result.bundle == "protoface")
    assert result.ok, result.errors
    assert [component.namespaced_id for component in result.components] == [
        "ext:protoface:ProtofaceModelComponent@official"
    ]
    loaded = result.components[0].klass()
    assert loaded.display_name == "Protoface"
    assert loaded.get_input("model_name").options == DEFAULT_MODELS
