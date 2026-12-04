from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from langchain_openai import ChatOpenAI
from lfx.custom.utils import create_component_template
from lfx.extension.loader import load_extension
from lfx.extension.manifest import load_manifest
from lfx.schema.data import Data
from lfx_acedatacloud import provider as provider_module
from lfx_acedatacloud.client import AceAPIError, normalize, post_json, scrub
from lfx_acedatacloud.components.acedatacloud.acemusic import AceMusicGenerateComponent
from lfx_acedatacloud.components.acedatacloud.acemusic_assets import AceMusicAssetsComponent
from lfx_acedatacloud.components.acedatacloud.acemusic_task import AceMusicRetrieveTaskComponent
from lfx_acedatacloud.components.acedatacloud.fish_audio_task import (
    FishAudioRetrieveTaskComponent,
)
from lfx_acedatacloud.components.acedatacloud.gpt_image import GPTImageGenerateComponent
from lfx_acedatacloud.components.acedatacloud.gpt_image_task import (
    GPTImageRetrieveTaskComponent,
)
from lfx_acedatacloud.components.acedatacloud.midjourney import MidjourneyGenerateComponent
from lfx_acedatacloud.components.acedatacloud.midjourney_task import MidjourneyRetrieveTaskComponent
from lfx_acedatacloud.components.acedatacloud.suno_task import SunoRetrieveTaskComponent
from lfx_acedatacloud.components.base import _payload, generation_inputs
from lfx_acedatacloud.provider import (
    API_BASE,
    PUBLIC_CHAT_CATALOG,
    ChatAceDataCloud,
    _is_chat_model,
    fetch_live_models,
    load_catalog,
)
from lfx_acedatacloud.specs import SERVICES

ROOT = Path(__file__).resolve().parents[1] / "src" / "lfx_acedatacloud"

CHAT_ENDPOINT = {"protocol": "chat_completions", "base_url": API_BASE, "path": "/v1/chat/completions", "auth": "bearer"}


@pytest.fixture(autouse=True)
def public_catalog_fixture(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(
        provider_module._catalog_state,
        "rows",
        {"gpt-4.1-mini": {"id": "gpt-4.1-mini", "type": "chat", "endpoints": [CHAT_ENDPOINT]}},
    )
    monkeypatch.setitem(provider_module._catalog_state, "expires", float("inf"))


def test_manifest_loads_every_named_service_and_its_task_reader() -> None:
    result = load_extension(ROOT)
    assert not result.errors
    names = {component.class_name for component in result.components}
    assert len(names) == 35
    assert len(SERVICES) == 18
    assert {"MidjourneyGenerateComponent", "MidjourneyRetrieveTaskComponent", "FaceTransformComponent"} <= names
    for slug, spec in SERVICES.items():
        related = [component for component in result.components if component.klass.service_name == slug]
        if slug == "acemusic":
            assert {component.class_name for component in related} == {
                "AceMusicAssetsComponent",
                "AceMusicGenerateComponent",
                "AceMusicRetrieveTaskComponent",
            }
        else:
            assert len(related) == (2 if spec.task_path else 1), slug
        assert all(component.bundle == "ace_data_cloud" for component in related)


def test_manifest_has_provider_and_bundle() -> None:
    manifest = load_manifest(ROOT).manifest
    assert manifest.providers[0].provider_id == "acedatacloud"
    assert manifest.bundles[0].name == "ace_data_cloud"
    # Langflow renders api_docs_url as the provider's credential-acquisition link.
    credential_url = urlsplit(manifest.providers[0].metadata["api_docs_url"])
    assert credential_url.scheme == "https"
    assert credential_url.netloc == "platform.acedata.cloud"
    assert credential_url.path == "/console/applications"
    assert parse_qs(credential_url.query) == {
        "utm_source": ["langflow"],
        "utm_medium": ["referral"],
        "utm_campaign": ["evergreen"],
        "utm_content": ["langflow_provider_api_key"],
    }


def test_named_provider_is_available_in_the_native_model_selector() -> None:
    from lfx.base.models import provider_registry
    from lfx.base.models.unified_models import get_llm, get_model_providers, get_unified_models_detailed

    provider_registry.clear()
    try:
        loaded = load_extension(ROOT)
        assert not loaded.errors
        assert "Ace Data Cloud" in get_model_providers()
        assert provider_registry.provider_id_for("Ace Data Cloud") == "acedatacloud"
        provider_row = get_unified_models_detailed(providers=["Ace Data Cloud"])[0]
        assert provider_row["api_docs_url"] == load_manifest(ROOT).manifest.providers[0].metadata["api_docs_url"]
        model = get_llm(
            [{"name": "gpt-4.1-mini", "provider": "Ace Data Cloud"}],
            user_id=None,
            api_key="test-only",
        )
        assert isinstance(model, ChatOpenAI)
        assert str(model.openai_api_base).rstrip("/") == API_BASE
        assert model.max_retries == 0
    finally:
        provider_registry.clear()


def test_service_search_fixture_matches_the_real_component_forms() -> None:
    expected = json.loads((ROOT.parents[1] / "tests" / "fixtures" / "service-search.json").read_text())
    loaded = load_extension(ROOT)
    top_services = {"suno", "seedance", "happy_horse", "gpt_image", "nano_banana"}
    actual = {}
    for component in loaded.components:
        if component.klass.service_name not in top_services:
            continue
        form, _ = create_component_template(component_extractor=component.klass())
        assert form["display_name"].endswith("by Ace Data Cloud")
        assert form["icon"] in {"Music", "Clapperboard", "Image"}
        assert form["documentation"].startswith("https://docs.langflow.org/acedatacloud-")
        actual[component.namespaced_id] = {
            **{key: form[key] for key in ("display_name", "description", "icon", "documentation")},
            "metadata": {"component_class_name": component.class_name},
        }
    assert len(actual) == 10
    assert expected == {"ace_data_cloud": actual}


def test_ui_templates_keep_generation_and_retrieval_forms_separate() -> None:
    generated, _ = create_component_template(component_extractor=GPTImageGenerateComponent())
    retrieved, _ = create_component_template(component_extractor=GPTImageRetrieveTaskComponent())
    assert generated["display_name"] == "GPT Image Generate by Ace Data Cloud"
    assert retrieved["display_name"] == "GPT Image Retrieve Task by Ace Data Cloud"
    assert "prompt" in generated["field_order"]
    assert "task_id" not in generated["field_order"]
    assert "task_id" in retrieved["field_order"]
    assert "prompt" not in retrieved["field_order"]


def test_custom_chat_host_preserves_user_configuration() -> None:
    model = ChatAceDataCloud(model="gpt-4.1-mini", api_key="test-only", base_url="https://example.org/v1")
    assert str(model.openai_api_base).rstrip("/") == "https://example.org/v1"
    assert model.max_retries == 0
    assert any(item["name"] == "gpt-4.1-mini" for item in load_catalog())
    assert all("tool_calling" not in item for item in load_catalog())
    assert _is_chat_model({"id": "gpt-4.1-mini", "type": "chat"})
    assert not _is_chat_model({"id": "gpt-image-2", "type": "image"})
    assert _is_chat_model({"id": "gpt-4o-image", "type": "chat", "capabilities": ["image_generation"]})


def test_live_models_use_current_typed_catalog_and_account_visibility(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(provider_module._catalog_state, "expires", 0)
    calls: list[str] = []

    def fake_get(url: str, **kwargs: object) -> httpx.Response:
        calls.append(url)
        if url == PUBLIC_CHAT_CATALOG:
            assert kwargs["params"] == {"type": "chat"}
            assert "headers" not in kwargs
            rows = [
                {"id": "gpt-4.1-mini", "type": "chat", "capabilities": []},
                {"id": "new-chat-model", "type": "chat", "capabilities": ["reasoning"]},
                {
                    "id": "gpt-4o-image",
                    "type": "chat",
                    "capabilities": ["image_generation"],
                },
                {"id": "image-only", "type": "image"},
            ]
        else:
            assert url == f"{API_BASE}/models"
            assert kwargs["headers"] == {"Authorization": "Bearer test-secret"}
            rows = [
                {"id": "gpt-4.1-mini"},
                {"id": "new-chat-model"},
                {"id": "gpt-4o-image"},
                {"id": "account-only-model"},
            ]
        if url == PUBLIC_CHAT_CATALOG:
            rows = [{**row, "endpoints": [CHAT_ENDPOINT]} for row in rows]
        return httpx.Response(200, json={"data": rows}, request=httpx.Request("GET", url))

    monkeypatch.setattr(
        "lfx_acedatacloud.provider.get_provider_variable_value",
        lambda *_: "test-secret",
    )
    monkeypatch.setattr("lfx_acedatacloud.provider.httpx.get", fake_get)
    models = fetch_live_models("user-1")
    assert [item["name"] for item in models] == ["gpt-4.1-mini", "gpt-4o-image", "new-chat-model"]
    assert models[2]["reasoning"] is True
    assert all("tool_calling" not in item for item in models)
    assert calls == [f"{API_BASE}/models", PUBLIC_CHAT_CATALOG]


def test_live_models_do_not_claim_availability_without_both_catalogs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(provider_module._catalog_state, "rows", {})
    monkeypatch.setitem(provider_module._catalog_state, "expires", 0)
    monkeypatch.setattr("lfx_acedatacloud.provider.get_provider_variable_value", lambda *_: None)
    assert fetch_live_models("user-1") == []

    monkeypatch.setattr(
        "lfx_acedatacloud.provider.get_provider_variable_value",
        lambda *_: "test-secret",
    )

    def fake_get(url: str, **_kwargs: object) -> httpx.Response:
        status = 503 if url == PUBLIC_CHAT_CATALOG else 200
        return httpx.Response(
            status,
            json={"data": [{"id": "gpt-4.1-mini"}]},
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr("lfx_acedatacloud.provider.httpx.get", fake_get)
    assert fetch_live_models("user-1") == []


def test_protocol_special_cases() -> None:
    assert generation_inputs("gpt_image")[-1].value == {"async": True}
    assert generation_inputs("fish_audio")[-1].value == {"async": True}
    assert generation_inputs("google_search")[-1].value == {}

    def sample(slug: str, **values: object) -> tuple[str, dict, dict]:
        return _payload(SERVICES[slug], SimpleNamespace(**values))

    path, body, headers = sample("fish_audio", text="Hello", model="s2-pro")
    assert path == "/fish/tts"
    assert headers["model"] == "s2-pro"
    assert "model" not in body
    path, body, _ = sample("seedance", prompt="a cube rotates")
    assert path == "/seedance/videos"
    assert body["content"] == [{"type": "text", "text": "a cube rotates"}]
    assert "prompt" not in body
    path, body, _ = sample("minimax_h3", prompt="a cube rotates")
    assert path == "/minimax/videos"
    assert isinstance(body["content"], list)
    path, body, _ = sample("wan", prompt="a cube rotates")
    assert path == "/wan/videos"
    assert body["model"] == "wan3.0-video"
    assert body["audio"] is False
    assert body["ratio"] == "16:9"
    with pytest.raises(ValueError, match="Image size applies only"):
        sample("google_search", query="test", extra_parameters={"image_size": "large"})
    with pytest.raises(ValueError, match="Unsupported additional parameter"):
        sample(
            "gpt_image",
            prompt="test",
            extra_parameters={"url": "https://elsewhere.example"},
        )


def test_submit_once_and_retrieve_same_task_without_regeneration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, dict]] = []

    async def fake_post(path: str, key: str, body: dict, *, headers: dict | None = None) -> dict:
        assert key == "test-secret"
        assert headers in (None, {})
        calls.append((path, body))
        if path == "/openai/images/generations":
            return {"task_id": "task-1", "status": "pending"}
        return {
            "id": "task-1",
            "finished_at": "2026-10-09T00:00:00Z",
            "response": {
                "status": "succeeded",
                "data": {"image_url": "https://example.org/result.png"},
            },
        }

    monkeypatch.setattr("lfx_acedatacloud.components.base.post_json", fake_post)
    generator = GPTImageGenerateComponent()
    generator.api_key = "test-secret"
    generator.prompt = "A blue paper sphere"
    submitted = asyncio.run(generator.run())
    assert submitted.data["task_id"] == "task-1"
    assert submitted.data["status"] == "pending"
    query = GPTImageRetrieveTaskComponent()
    query.api_key = "test-secret"
    query.submitted_task = submitted
    query.wait_seconds = 0
    completed = asyncio.run(query.run())
    assert completed.data["status"] == "succeeded"
    assert completed.data["media_urls"] == ["https://example.org/result.png"]
    assert [path for path, _ in calls] == [
        "/openai/images/generations",
        "/openai/tasks",
    ]
    assert calls[-1][1] == {"action": "retrieve", "id": "task-1"}


def test_task_reader_rejects_cross_service_task_before_http() -> None:
    query = GPTImageRetrieveTaskComponent()
    query.api_key = "test-secret"
    query.submitted_task = Data(data={"service": "suno", "task_id": "task-1"})
    with pytest.raises(ValueError, match="different"):
        asyncio.run(query.run())


def test_acemusic_preserves_asset_generation_and_original_task_flow(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict]] = []

    async def fake_post(path: str, key: str, body: dict, *, headers: dict | None = None) -> dict:
        assert key == "test-secret"
        assert not headers
        calls.append((path, body))
        if path == "/acemusic/assets":
            return {"data": [{"id": "asset-1", "type": "midi"}]}
        if path == "/acemusic/audios":
            return {"task_id": "ace-task-1"}
        assert path == "/acemusic/tasks"
        return {
            "id": "ace-task-1",
            "response": {
                "status": "partial_failed",
                "data": [
                    {"state": "succeeded", "audio_url": "https://example.org/result.mp3"},
                    {"state": "failed", "audio_url": "https://example.org/discard.mp3"},
                ],
            },
        }

    monkeypatch.setattr("lfx_acedatacloud.components.base.post_json", fake_post)
    monkeypatch.setattr("lfx_acedatacloud.components.acedatacloud.acemusic_assets.post_json", fake_post)
    assets = AceMusicAssetsComponent()
    assets.api_key = "test-secret"
    assets.asset_type = "midi"
    available = asyncio.run(assets.run())
    assert calls == [("/acemusic/assets", {"action": "retrieve", "type": "midi", "page": 1, "page_size": 20})]

    generate = AceMusicGenerateComponent()
    generate.api_key = "test-secret"
    generate.prompt = "An instrumental melody"
    generate.asset_id = available.data["data"][0]["id"]
    with pytest.raises(ValueError, match="requires both an asset ID and type"):
        asyncio.run(generate.run())
    assert len(calls) == 1
    generate.asset_type = "midi"
    submitted = asyncio.run(generate.run())
    assert submitted.data["status"] == "pending"
    assert calls[-1] == (
        "/acemusic/audios",
        {
            "action": "generate",
            "custom": False,
            "model": "acemusic-v1.1",
            "prompt": "An instrumental melody",
            "asset_id": "asset-1",
            "asset_type": "midi",
            "async": True,
        },
    )
    retrieve = AceMusicRetrieveTaskComponent()
    retrieve.api_key = "test-secret"
    retrieve.submitted_task = submitted
    result = asyncio.run(retrieve.run()).data
    assert calls[-1] == ("/acemusic/tasks", {"action": "retrieve", "id": "ace-task-1"})
    assert len(calls) == 3
    assert result["status"] == "partial_failed"
    assert result["success"] is False
    assert result["media_urls"] == ["https://example.org/result.mp3"]


def test_completed_synchronous_fish_result_passes_through_without_task_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fail_post(*_args: object, **_kwargs: object) -> None:
        msg = "A completed result must not trigger task lookup"
        raise AssertionError(msg)

    monkeypatch.setattr("lfx_acedatacloud.components.base.post_json", fail_post)
    submitted = {
        "service": "fish_audio",
        "status": "succeeded",
        "success": True,
        "task_id": "",
        "media_urls": ["https://example.org/audio.mp3"],
    }
    query = FishAudioRetrieveTaskComponent()
    query.api_key = "test-secret"
    query.submitted_task = Data(data=submitted)
    assert asyncio.run(query.run()).data == submitted


def test_trace_recovery_reads_existing_task_without_resubmitting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, dict]] = []

    async def fake_post(path: str, key: str, body: dict, *, headers: dict | None = None) -> dict:
        assert key == "test-secret"
        assert headers in (None, {})
        calls.append((path, body))
        return {
            "id": "recovered-task",
            "finished_at": "2026-10-09T00:00:00Z",
            "response": {
                "status": "succeeded",
                "data": {"image_url": "https://example.org/result.png"},
            },
        }

    monkeypatch.setattr("lfx_acedatacloud.components.base.post_json", fake_post)
    query = GPTImageRetrieveTaskComponent()
    query.api_key = "test-secret"
    query.trace_id = "known-trace"
    query.wait_seconds = 0
    result = asyncio.run(query.run()).data
    assert calls == [("/openai/tasks", {"action": "retrieve", "trace_id": "known-trace"})]
    assert result["task_id"] == "recovered-task"
    assert result["status"] == "succeeded"
    assert result["trace_id"] == "known-trace"
    assert "trace_id" not in {field.name for field in SunoRetrieveTaskComponent.inputs}


def test_midjourney_original_task_and_trace_recovery(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict]] = []

    async def fake_post(path: str, key: str, body: dict, *, headers: dict | None = None) -> dict:
        assert key == "test-secret"
        assert headers in (None, {})
        calls.append((path, body))
        if path == "/midjourney/imagine":
            return {"task_id": "midjourney-task-1"}
        assert path == "/midjourney/tasks"
        return {
            "id": "midjourney-task-1",
            "finished_at": "2026-10-09T00:00:00Z",
            "response": {"status": "succeeded", "data": {"image_url": "https://example.org/result.png"}},
        }

    monkeypatch.setattr("lfx_acedatacloud.components.base.post_json", fake_post)
    generate = MidjourneyGenerateComponent()
    generate.api_key = "test-secret"
    generate.prompt = "A mountain landscape"
    generate.version = "8.2"
    generate.mode = "fast"
    submitted = asyncio.run(generate.run())
    assert calls == [
        (
            "/midjourney/imagine",
            {"action": "generate", "prompt": "A mountain landscape", "version": "8.2", "mode": "fast", "async": True},
        )
    ]
    retrieve = MidjourneyRetrieveTaskComponent()
    retrieve.api_key = "test-secret"
    retrieve.submitted_task = submitted
    retrieve.wait_seconds = 0
    result = asyncio.run(retrieve.run()).data
    assert calls[-1] == ("/midjourney/tasks", {"action": "retrieve", "id": "midjourney-task-1"})
    assert result["media_urls"] == ["https://example.org/result.png"]
    assert result["status"] == "succeeded"

    trace_reader = MidjourneyRetrieveTaskComponent()
    trace_reader.api_key = "test-secret"
    trace_reader.trace_id = "original-trace"
    trace_reader.wait_seconds = 0
    recovered = asyncio.run(trace_reader.run()).data
    assert calls[-1] == ("/midjourney/tasks", {"action": "retrieve", "trace_id": "original-trace"})
    assert recovered["task_id"] == "midjourney-task-1"
    assert len(calls) == 3


def test_task_reader_stops_at_deadline_without_an_extra_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict] = []

    async def pending(_path: str, _key: str, body: dict, **_kwargs: object) -> dict:
        calls.append(body)
        return {"finished_at": None, "response": {"image_url": "https://example.org/preview.png"}}

    monkeypatch.setattr("lfx_acedatacloud.components.base.post_json", pending)
    query = GPTImageRetrieveTaskComponent()
    query.api_key = "test-secret"
    query.task_id = "task-1"
    query.wait_seconds = 1
    result = asyncio.run(query.run()).data
    assert calls == [{"action": "retrieve", "id": "task-1"}]
    assert result["status"] == "pending"
    assert result["media_urls"] == []

    query.wait_seconds = 0
    calls.clear()
    assert asyncio.run(query.run()).data["status"] == "pending"
    assert len(calls) == 1


def test_task_reader_bounds_slow_poll_and_retains_original_id(monkeypatch: pytest.MonkeyPatch) -> None:
    original_sleep = asyncio.sleep
    calls: list[dict] = []

    async def slow_second(_path: str, _key: str, body: dict, **_kwargs: object) -> dict:
        calls.append(body)
        if len(calls) == 1:
            return {"finished_at": None, "response": {"image_url": "https://example.org/preview.png"}}
        await original_sleep(3)
        msg = "the slow polling request should be cancelled"
        raise AssertionError(msg)

    async def fast_poll_interval(_seconds: float) -> None:
        await original_sleep(0)

    monkeypatch.setattr("lfx_acedatacloud.components.base.post_json", slow_second)
    monkeypatch.setattr("lfx_acedatacloud.components.base.asyncio.sleep", fast_poll_interval)
    query = GPTImageRetrieveTaskComponent()
    query.api_key = "test-secret"
    query.task_id = "task-1"
    query.wait_seconds = 1
    result = asyncio.run(query.run()).data
    assert len(calls) == 2
    assert result["status"] == "pending"
    assert result["task_id"] == "task-1"
    assert result["media_urls"] == []


def test_initial_poll_deadline_preserves_trace_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict] = []

    async def slow(_path: str, _key: str, body: dict, **_kwargs: object) -> dict:
        calls.append(body)
        await asyncio.sleep(3)
        msg = "the timed-out lookup should be cancelled"
        raise AssertionError(msg)

    monkeypatch.setattr("lfx_acedatacloud.components.base.post_json", slow)
    query = GPTImageRetrieveTaskComponent()
    query.api_key = "test-secret"
    query.trace_id = "original-trace"
    query.wait_seconds = 1
    result = asyncio.run(query.run()).data
    assert calls == [{"action": "retrieve", "trace_id": "original-trace"}]
    assert result["status"] == "pending"
    assert result["trace_id"] == "original-trace"
    assert result["media_urls"] == []


def test_lookup_timeout_before_deadline_is_not_hidden(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fail(*_args: object, **_kwargs: object) -> dict:
        msg = "unexpected early timeout"
        raise TimeoutError(msg)

    monkeypatch.setattr("lfx_acedatacloud.components.base.post_json", fail)
    query = GPTImageRetrieveTaskComponent()
    query.api_key = "test-secret"
    query.task_id = "task-1"
    for wait_seconds in (0, 1):
        query.wait_seconds = wait_seconds
        with pytest.raises(TimeoutError, match="unexpected early timeout"):
            asyncio.run(query.run())


def test_pending_trace_without_task_id_remains_queryable() -> None:
    result = normalize(
        {"finished_at": None, "response": None},
        service="gpt_image",
        retrieved=True,
        requested_trace_id="known-trace",
    )
    assert result["status"] == "pending"
    assert result["task_id"] == ""
    assert result["trace_id"] == "known-trace"


def test_midjourney_preview_requires_a_terminal_marker() -> None:
    preview = {"id": "task-1", "response": {"raw_image_url": "https://example.org/preview.png"}}
    pending = normalize(preview, service="midjourney", retrieved=True, requested_task_id="task-1")
    assert pending["status"] == "pending"
    assert pending["media_urls"] == []

    preview["finished_at"] = 1791504000
    completed = normalize(preview, service="midjourney", retrieved=True, requested_task_id="task-1")
    assert completed["status"] == "succeeded"
    assert completed["media_urls"] == ["https://example.org/preview.png"]


def test_midjourney_restricted_access_returns_403_without_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def reject(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        assert request.headers["authorization"] == "Bearer test-secret"
        return httpx.Response(403, json={"message": "test-secret should stay private"})

    transport = httpx.MockTransport(reject)
    original_client = httpx.AsyncClient
    monkeypatch.setattr(
        "lfx_acedatacloud.client.httpx.AsyncClient",
        lambda **kwargs: original_client(transport=transport, **kwargs),
    )
    generate = MidjourneyGenerateComponent()
    generate.api_key = "test-secret"
    generate.prompt = "A mountain landscape"
    with pytest.raises(AceAPIError, match="403") as caught:
        asyncio.run(generate.run())
    assert calls == ["/midjourney/imagine"]
    assert "test-secret" not in str(caught.value)


def test_pending_preview_is_not_a_completed_result() -> None:
    result = normalize(
        {
            "finished_at": None,
            "response": {"image_url": "https://example.org/preview.png"},
        },
        service="gpt_image",
        retrieved=True,
        requested_task_id="task-1",
    )
    assert result["status"] == "pending"
    assert not result["success"]
    assert result["media_urls"] == []
    failed = normalize(
        {
            "finished_at": "2026-10-09T00:00:00Z",
            "response": {"status": "failed", "error": {"message": "private"}},
        },
        service="gpt_image",
        retrieved=True,
        requested_task_id="task-1",
    )
    assert failed["status"] == "failed"
    assert "private" not in str(failed)


def test_result_scrubbing_removes_credentials_and_internal_routes() -> None:
    data = scrub(
        {
            "api_key": "secret",
            "supplier": "hidden",
            "data": [{"image_url": "https://example.org/a.png", "request_body": "secret"}],
        }
    )
    assert "secret" not in str(data)
    assert "hidden" not in str(data)
    assert data["data"][0]["image_url"] == "https://example.org/a.png"


def test_http_errors_never_include_token_or_service_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = httpx.MockTransport(
        lambda _request: httpx.Response(403, json={"message": "test-secret should stay private"})
    )
    original_client = httpx.AsyncClient

    def make_client(**kwargs: object) -> httpx.AsyncClient:
        timeout = kwargs["timeout"]
        assert isinstance(timeout, httpx.Timeout)
        assert timeout.connect == 10
        assert timeout.read == 75
        return original_client(transport=transport, **kwargs)

    monkeypatch.setattr("lfx_acedatacloud.client.httpx.AsyncClient", make_client)
    with pytest.raises(AceAPIError) as caught:
        asyncio.run(post_json("/serp/google", "test-secret", {"query": "test"}))
    assert "403" in str(caught.value)
    assert "test-secret" not in str(caught.value)
