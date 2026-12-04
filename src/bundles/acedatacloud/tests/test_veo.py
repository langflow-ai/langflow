"""Veo request and original-task contracts without billable API calls."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from lfx.components.input_output.text import TextInputComponent
from lfx.custom.utils import create_component_template
from lfx.graph import Graph
from lfx_acedatacloud.client import AceAPIError, normalize
from lfx_acedatacloud.components.acedatacloud.veo import VeoGenerateComponent
from lfx_acedatacloud.components.acedatacloud.veo_task import VeoRetrieveTaskComponent
from lfx_acedatacloud.components.base import _payload
from lfx_acedatacloud.specs import SERVICES


def request(**values: object) -> tuple[str, dict, dict]:
    return _payload(SERVICES["veo"], SimpleNamespace(**values))


def test_legacy_text_flow_keeps_its_request() -> None:
    # Saved nodes from the previous package do not have action or image_urls.
    path, body, _ = request(prompt="A bird flies", extra_parameters={"async": True})
    assert path == "/veo/videos"
    assert body == {
        "action": "text2video",
        "prompt": "A bird flies",
        "model": "veo31-fast",
        "aspect_ratio": "16:9",
        "async": True,
    }


@pytest.mark.parametrize("count", [1, 2])
def test_frames_use_one_or_two_urls_without_requiring_prompt(count: int) -> None:
    urls = [f"https://example.org/frame-{i}.png" for i in range(count)]
    path, body, _ = request(
        action="image2video",
        model="veo31",
        image_urls=urls,
        extra_parameters={"async": "true", "resolution": "1080p"},
    )
    assert path == "/veo/videos"
    assert body["action"] == "image2video"
    assert body["image_urls"] == urls
    assert body["model"] == "veo31"
    assert body["async"] is True
    assert "prompt" not in body


@pytest.mark.parametrize("count", [1, 3])
def test_ingredients_use_the_endpoint_fixed_model(count: int) -> None:
    urls = [f"https://example.org/reference-{i}.png" for i in range(count)]
    _, body, _ = request(
        action="ingredients2video",
        image_urls=urls,
        extra_parameters={"translation": "false"},
    )
    assert body["action"] == "ingredients2video"
    assert body["image_urls"] == urls
    assert body["model"] == "veo31-fast-ingredients"
    assert body["translation"] is False


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"prompt": ""}, "Prompt is required"),
        (
            {"prompt": "A bird", "image_urls": ["https://example.org/a.png"]},
            "only accepted",
        ),
        ({"action": "image2video"}, "1 to 2"),
        (
            {"action": "image2video", "image_urls": ["https://example.org/a"] * 3},
            "1 to 2",
        ),
        (
            {
                "action": "ingredients2video",
                "image_urls": ["https://example.org/a"] * 4,
            },
            "1 to 3",
        ),
        (
            {"action": "image2video", "image_urls": ["https://secret@example.org/a"]},
            "without credentials",
        ),
        (
            {"action": "image2video", "image_urls": ["file:///tmp/image.png"]},
            "HTTP\\(S\\)",
        ),
        (
            {"prompt": "A bird", "model": "veo31-fast-ingredients"},
            "supported Veo model",
        ),
        ({"prompt": "A bird", "extra_parameters": {"resolution": "4k"}}, "4K is only"),
        (
            {
                "action": "image2video",
                "model": "veo31",
                "image_urls": ["https://example.org/a"],
                "extra_parameters": {"resolution": "4k"},
            },
            "4K is only",
        ),
        (
            {
                "action": "ingredients2video",
                "image_urls": ["https://example.org/a"],
                "extra_parameters": {"resolution": "4k"},
            },
            "4K is only",
        ),
        (
            {"prompt": "A bird", "extra_parameters": {"async": "yes"}},
            "Async must be true or false",
        ),
    ],
)
def test_invalid_inputs_fail_before_submission(values: dict, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        request(**values)


def test_valid_4k_and_native_form() -> None:
    _, body, _ = request(prompt="A bird", model="veo31", extra_parameters={"resolution": "4k"})
    assert body["resolution"] == "4k"
    form, _ = create_component_template(component_extractor=VeoGenerateComponent())
    reader, _ = create_component_template(component_extractor=VeoRetrieveTaskComponent())
    assert {"action", "image_urls", "prompt", "model"} <= set(form["field_order"])
    assert form["template"]["image_urls"]["list"] is True
    assert form["display_name"] == "Veo Generate by Ace Data Cloud"
    assert reader["display_name"] == "Veo Retrieve Task by Ace Data Cloud"
    assert form["icon"] == reader["icon"] == "Clapperboard"
    assert form["documentation"] == "https://github.com/AceDataCloud/LangflowAceDataCloud/blob/main/guides/veo.md"
    assert reader["documentation"] == form["documentation"]


def test_connected_reader_uses_the_original_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = []

    async def transport(path: str, key: str, body: dict, **_: object) -> dict:
        assert key == "fixture-only"
        calls.append((path, body.copy()))
        if path == "/veo/videos":
            return {"success": True, "task_id": "original-task"}
        return {
            "id": "original-task",
            "finished_at": 1,
            "response": {
                "success": True,
                "data": [{"state": "succeeded", "video_url": "https://example.org/video.mp4"}],
            },
        }

    monkeypatch.setattr("lfx_acedatacloud.components.base.post_json", transport)
    generator = VeoGenerateComponent()
    generator.api_key = "fixture-only"
    generator.action = "image2video"
    generator.image_urls = ["https://example.org/frame.png"]
    submitted = asyncio.run(generator.run())
    reader = VeoRetrieveTaskComponent()
    reader.api_key = "fixture-only"
    reader.submitted_task = submitted
    completed = asyncio.run(reader.run()).data
    assert completed["status"] == "succeeded"
    assert completed["task_id"] == "original-task"
    assert completed["media_urls"] == ["https://example.org/video.mp4"]
    assert len(calls) == 2
    assert calls[0][0] == "/veo/videos"
    assert calls[0][1]["action"] == "image2video"
    assert calls[1] == ("/veo/tasks", {"action": "retrieve", "id": "original-task"})


def test_connected_message_supplies_a_reference_url(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    async def transport(path: str, key: str, body: dict, **_: object) -> dict:
        assert key == "fixture-only"
        calls.append((path, body.copy()))
        return {"success": True, "task_id": "original-task"}

    monkeypatch.setattr("lfx_acedatacloud.components.base.post_json", transport)
    source = TextInputComponent(_id="reference", input_value="https://example.org/frame.png")
    generator = VeoGenerateComponent(_id="veo").set(
        api_key="fixture-only", action="image2video", image_urls=[source.text_response]
    )
    graph = Graph(source, generator)
    asyncio.run(graph.arun(inputs=[{}], outputs=[generator.get_id()]))
    assert len(calls) == 1
    assert calls[0][0] == "/veo/videos"
    assert calls[0][1]["image_urls"] == ["https://example.org/frame.png"]


def test_pending_and_empty_video_are_not_success() -> None:
    response = {
        "id": "task-1",
        "finished_at": None,
        "response": {
            "success": True,
            "data": [{"video_url": "https://example.org/preview.mp4"}],
        },
    }
    pending = normalize(response, service="veo", retrieved=True, requested_task_id="task-1")
    assert pending["status"] == "pending"
    assert not pending["media_urls"]
    assert "preview.mp4" not in str(pending["result"])
    response["finished_at"] = 1
    response["response"] = {"success": True, "data": []}
    incomplete = normalize(response, service="veo", retrieved=True, requested_task_id="task-1")
    assert incomplete["status"] == "incomplete"
    assert not incomplete["success"]
    with pytest.raises(AceAPIError, match="requested task ID"):
        normalize(response, service="veo", retrieved=True, requested_task_id="other-task")


@pytest.mark.parametrize(
    ("finished_at", "items", "expected"),
    [
        (1, [], "incomplete"),
        (1, [{"state": "succeeded", "video_url": "https://example.org/video.mp4"}], "succeeded"),
        (None, [], "pending"),
    ],
)
def test_generate_honors_synchronous_terminal_marker(
    monkeypatch: pytest.MonkeyPatch, finished_at: object, items: list, expected: str
) -> None:
    calls = []

    async def transport(path: str, key: str, body: dict, **_: object) -> dict:
        assert key == "fixture-only"
        calls.append((path, body.copy()))
        return {"success": True, "task_id": "original-task", "finished_at": finished_at, "data": items}

    monkeypatch.setattr("lfx_acedatacloud.components.base.post_json", transport)
    generator = VeoGenerateComponent()
    generator.api_key = "fixture-only"
    generator.prompt = "A paper bird"
    generator.extra_parameters = {"async": False}
    result = asyncio.run(generator.run()).data
    assert result["status"] == expected
    assert result["success"] is (expected == "succeeded")
    assert result["task_id"] == "original-task"
    assert calls[0][0] == "/veo/videos"
    assert calls[0][1]["async"] is False
    assert len(calls) == 1


def test_wait_budget_cancels_a_slow_read_without_resubmitting(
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

    monkeypatch.setattr("lfx_acedatacloud.components.base.post_json", slow_read)
    reader = VeoRetrieveTaskComponent()
    reader.api_key = "fixture-only"
    reader.task_id = "original-task"
    reader.wait_seconds = 1

    async def run_with_outer_deadline():
        return await asyncio.wait_for(reader.run(), timeout=2)

    result = asyncio.run(run_with_outer_deadline()).data
    assert result["status"] == "pending"
    assert result["task_id"] == "original-task"
    assert calls == [("/veo/tasks", {"action": "retrieve", "id": "original-task"})]
    assert cancelled == [True]
