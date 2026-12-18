"""Hailuo's public action, original-task and delivered-video contracts."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from lfx.custom.utils import create_component_template
from lfx.extension.loader import load_extension
from lfx.graph import Graph
from lfx_acedatacloud_hailuo.client import AceAPIError, normalize, post_json
from lfx_acedatacloud_hailuo.components.acedatacloud.hailuo import HailuoGenerateComponent
from lfx_acedatacloud_hailuo.components.acedatacloud.hailuo_task import (
    HailuoRetrieveTaskComponent,
)
from lfx_acedatacloud_hailuo.components.base import _payload
from lfx_acedatacloud_hailuo.specs import SERVICES


def test_extension_discovers_the_two_stable_hailuo_nodes() -> None:
    root = Path(__file__).resolve().parents[1] / "src/lfx_acedatacloud_hailuo"
    loaded = load_extension(root)
    assert not loaded.errors
    assert {item.class_name for item in loaded.components} == {
        "HailuoGenerateComponent",
        "HailuoRetrieveTaskComponent",
    }
    assert {item.bundle for item in loaded.components} == {"ace_hailuo"}
    assert {item.klass.icon for item in loaded.components} == {"Hailuo"}


@pytest.mark.parametrize("model", ["minimax-i2v", "minimax-i2v-director"])
def test_image_models_require_first_image_before_sending(model: str) -> None:
    with pytest.raises(ValueError, match="First image URL"):
        _payload(SERVICES["hailuo"], SimpleNamespace(prompt="A bird flies", model=model))
    path, body, _ = _payload(
        SERVICES["hailuo"],
        SimpleNamespace(
            prompt="A bird flies",
            model=model,
            first_image_url="https://example.org/bird.png",
            extra_parameters={"async": True},
        ),
    )
    assert path == "/hailuo/videos"
    assert body == {
        "action": "generate",
        "prompt": "A bird flies",
        "model": model,
        "first_image_url": "https://example.org/bird.png",
        "async": True,
    }


def test_hailuo_rejects_unsupported_model_and_action() -> None:
    with pytest.raises(ValueError, match="supported Hailuo model"):
        _payload(SERVICES["hailuo"], SimpleNamespace(prompt="A bird flies", model="other"))
    with pytest.raises(ValueError, match="Unsupported additional parameter"):
        _payload(
            SERVICES["hailuo"],
            SimpleNamespace(prompt="A bird flies", extra_parameters={"action": "ping"}),
        )


@pytest.mark.parametrize(
    ("value", "expected"),
    [(True, True), (False, False), (1, True), (0, False), ("true", True), ("false", False), ("1", True), ("0", False)],
)
def test_hailuo_dict_editor_async_values_become_json_booleans(value: object, expected: object) -> None:
    callback = "https://example.org/callback"
    _, body, _ = _payload(
        SERVICES["hailuo"],
        SimpleNamespace(prompt="A bird flies", extra_parameters={"async": value, "callback_url": callback}),
    )
    assert body["async"] is expected
    assert body["callback_url"] == callback


@pytest.mark.parametrize("value", [2, -1, "yes", "", [], {}])
def test_hailuo_rejects_ambiguous_async_values(value: object) -> None:
    with pytest.raises(ValueError, match="Async must be true or false"):
        _payload(SERVICES["hailuo"], SimpleNamespace(prompt="A bird flies", extra_parameters={"async": value}))


def test_hailuo_rejects_non_string_callback_url() -> None:
    with pytest.raises(ValueError, match="Callback URL must be a string"):
        _payload(SERVICES["hailuo"], SimpleNamespace(prompt="A bird flies", extra_parameters={"callback_url": 123}))


def test_http_rate_limit_is_not_retried_or_allowed_to_expose_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = []
    original_client = httpx.AsyncClient

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(429, json={"error": {"message": "fixture-secret"}}, request=request)

    def client(**kwargs: object) -> httpx.AsyncClient:
        return original_client(transport=httpx.MockTransport(handle), **kwargs)

    monkeypatch.setattr("lfx_acedatacloud_hailuo.client.httpx.AsyncClient", client)
    with pytest.raises(AceAPIError, match="HTTP 429") as caught:
        asyncio.run(post_json("/hailuo/videos", "fixture-secret", {"action": "generate"}))
    assert len(calls) == 1
    assert calls[0].url.host == "api.acedata.cloud"
    assert calls[0].headers["Authorization"] == "Bearer fixture-secret"
    assert "fixture-secret" not in str(caught.value)


def test_hailuo_forms_and_same_task_fixture(monkeypatch: pytest.MonkeyPatch) -> None:
    generated, _ = create_component_template(component_extractor=HailuoGenerateComponent())
    retrieved, _ = create_component_template(component_extractor=HailuoRetrieveTaskComponent())
    assert {"prompt", "model", "first_image_url"} <= set(generated["field_order"])
    assert "task_id" in retrieved["field_order"]
    assert (
        generated["documentation"] == "https://github.com/AceDataCloud/LangflowAceDataCloud/blob/main/guides/hailuo.md"
    )
    assert retrieved["documentation"] == generated["documentation"]
    calls = []

    async def transport(path: str, key: str, body: dict, **_: object) -> dict:
        assert key == "fixture-only"
        calls.append((path, body.copy()))
        if path == "/hailuo/videos":
            return {"success": True, "task_id": "original-task"}
        return {
            "id": "original-task",
            "finished_at": 1,
            "response": {
                "success": True,
                "data": [{"state": "succeeded", "video_url": "https://example.org/video.mp4"}],
            },
        }

    monkeypatch.setattr("lfx_acedatacloud_hailuo.components.base.post_json", transport)
    generator = HailuoGenerateComponent()
    generator.api_key = "fixture-only"
    generator.prompt = "A bird flies"
    generator.extra_parameters = {"async": True}
    submitted = asyncio.run(generator.run())
    assert submitted.data["status"] == "pending"
    reader = HailuoRetrieveTaskComponent()
    reader.api_key = "fixture-only"
    reader.submitted_task = submitted
    reader.wait_seconds = 0
    completed = asyncio.run(reader.run()).data
    assert completed["status"] == "succeeded"
    assert completed["task_id"] == "original-task"
    assert completed["media_urls"] == ["https://example.org/video.mp4"]
    assert calls == [
        (
            "/hailuo/videos",
            {
                "action": "generate",
                "prompt": "A bird flies",
                "model": "minimax-t2v",
                "async": True,
            },
        ),
        ("/hailuo/tasks", {"action": "retrieve", "id": "original-task"}),
    ]


def test_hailuo_runs_a_connected_lfx_graph_without_resubmitting(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    async def transport(path: str, key: str, body: dict, **_: object) -> dict:
        assert key == "fixture-only"
        calls.append((path, body.copy()))
        if path == "/hailuo/videos":
            return {"success": True, "task_id": "original-task"}
        return {
            "id": "original-task",
            "finished_at": 1,
            "response": {
                "success": True,
                "data": [{"state": "succeeded", "video_url": "https://example.org/video.mp4"}],
            },
        }

    monkeypatch.setattr("lfx_acedatacloud_hailuo.components.base.post_json", transport)
    generator = HailuoGenerateComponent(_id="generator").set(
        api_key="fixture-only", prompt="A bird flies", extra_parameters={"async": True}
    )
    reader = HailuoRetrieveTaskComponent(_id="reader").set(
        api_key="fixture-only", submitted_task=generator.run, wait_seconds=0
    )
    graph = Graph(start=generator, end=reader)

    async def run_graph() -> None:
        _ = [event async for event in graph.async_start()]

    asyncio.run(run_graph())
    result = graph.get_vertex("reader").built_object["result"].data
    assert result["status"] == "succeeded"
    assert result["media_urls"] == ["https://example.org/video.mp4"]
    assert calls == [
        ("/hailuo/videos", {"action": "generate", "prompt": "A bird flies", "model": "minimax-t2v", "async": True}),
        ("/hailuo/tasks", {"action": "retrieve", "id": "original-task"}),
    ]


def test_hailuo_hides_previews_and_does_not_report_empty_delivery_as_success() -> None:
    response = {
        "id": "task-1",
        "finished_at": None,
        "response": {
            "success": True,
            "data": [{"video_url": "https://example.org/preview.mp4"}],
        },
    }
    pending = normalize(response, service="hailuo", retrieved=True, requested_task_id="task-1")
    assert pending["status"] == "pending"
    assert not pending["media_urls"]
    assert "preview.mp4" not in str(pending["result"])
    response.pop("finished_at")
    unknown = normalize(response, service="hailuo", retrieved=True, requested_task_id="task-1")
    assert unknown["status"] == "pending"
    assert not unknown["media_urls"]
    response["finished_at"] = 1
    response["response"] = {"success": True, "data": []}
    incomplete = normalize(response, service="hailuo", retrieved=True, requested_task_id="task-1")
    assert incomplete["status"] == "incomplete"
    assert not incomplete["success"]
    assert not incomplete["media_urls"]
    assert normalize({"success": True, "data": []}, service="hailuo")["status"] == "incomplete"


def test_hailuo_requires_the_original_task_and_preserves_failure() -> None:
    with pytest.raises(AceAPIError, match="requested task ID"):
        normalize(
            {
                "id": "other-task",
                "finished_at": 1,
                "response": {"video_url": "https://example.org/video.mp4"},
            },
            service="hailuo",
            retrieved=True,
            requested_task_id="task-1",
        )
    failure = normalize(
        {
            "id": "task-1",
            "finished_at": None,
            "response": {"success": False, "error": {"message": "private"}},
        },
        service="hailuo",
        retrieved=True,
        requested_task_id="task-1",
    )
    assert failure["status"] == "failed"
    assert "private" not in str(failure)


@pytest.mark.parametrize(
    ("finished_at", "items", "expected"),
    [
        (1, [], "incomplete"),
        (1, [{"state": "succeeded", "video_url": "https://example.org/video.mp4"}], "succeeded"),
        (None, [], "pending"),
    ],
)
def test_hailuo_generate_honors_synchronous_terminal_marker(
    monkeypatch: pytest.MonkeyPatch, finished_at: object, items: list, expected: str
) -> None:
    calls = []

    async def transport(path: str, key: str, body: dict, **_: object) -> dict:
        assert key == "fixture-only"
        calls.append((path, body.copy()))
        return {"success": True, "task_id": "original-task", "finished_at": finished_at, "data": items}

    monkeypatch.setattr("lfx_acedatacloud_hailuo.components.base.post_json", transport)
    generator = HailuoGenerateComponent()
    generator.api_key = "fixture-only"
    generator.prompt = "A paper bird"
    generator.extra_parameters = {"async": False}
    result = asyncio.run(generator.run()).data
    assert result["status"] == expected
    assert result["success"] is (expected == "succeeded")
    assert result["task_id"] == "original-task"
    assert calls[0][0] == "/hailuo/videos"
    assert calls[0][1]["async"] is False
    assert len(calls) == 1


def test_hailuo_wait_budget_cancels_a_slow_read_without_resubmitting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = []
    cancelled = []

    async def slow_read(path: str, key: str, body: dict, **_: object) -> dict:
        assert key == "fixture-only"
        calls.append((path, body.copy()))
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.append(True)
        return {}

    monkeypatch.setattr("lfx_acedatacloud_hailuo.components.base.post_json", slow_read)
    reader = HailuoRetrieveTaskComponent()
    reader.api_key = "fixture-only"
    reader.task_id = "original-task"
    reader.wait_seconds = 1

    async def run_with_outer_deadline():
        return await asyncio.wait_for(reader.run(), timeout=2)

    result = asyncio.run(run_with_outer_deadline()).data
    assert result["status"] == "pending"
    assert result["task_id"] == "original-task"
    assert calls == [("/hailuo/tasks", {"action": "retrieve", "id": "original-task"})]
    assert cancelled == [True]
