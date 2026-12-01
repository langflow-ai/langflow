from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from lfx.custom.utils import create_component_template
from lfx_acedatacloud.client import AceAPIError
from lfx_acedatacloud.components.acedatacloud.face_transform import (
    FaceTransformComponent,
)
from lfx_acedatacloud.components.base import _payload
from lfx_acedatacloud.specs import SERVICES

IMAGE = "https://example.test/fixture.png"
TARGET = "https://example.test/target.png"
API_KEY = "fixture-application-key"


def mock_face_api(monkeypatch, response: dict, status: int = 200) -> list[httpx.Request]:
    calls: list[httpx.Request] = []

    def reply(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(status, json=response)

    client = httpx.AsyncClient

    def make_client(**options: object) -> httpx.AsyncClient:
        return client(transport=httpx.MockTransport(reply), **options)

    monkeypatch.setattr("lfx_acedatacloud.client.httpx.AsyncClient", make_client)
    return calls


@pytest.mark.parametrize(
    ("action", "extra", "path", "expected"),
    [
        (
            "keypoints",
            {"mode": 1, "face_model_version": "3.0", "need_rotate_detection": 0},
            "/face/analyze",
            {
                "image_url": IMAGE,
                "mode": 1,
                "face_model_version": "3.0",
                "need_rotate_detection": 0,
            },
        ),
        (
            "beautify",
            {"smoothing": 13, "whitening": 27, "face_lifting": 51, "eye_enlarging": 42},
            "/face/beautify",
            {
                "image_url": IMAGE,
                "smoothing": 13,
                "whitening": 27,
                "face_lifting": 51,
                "eye_enlarging": 42,
            },
        ),
        (
            "age",
            {"age_infos": [{"age": 10}, {"age": 80}]},
            "/face/change-age",
            {"image_url": IMAGE, "age_infos": [{"age": 10}, {"age": 80}]},
        ),
        (
            "gender",
            {
                "gender_infos": [
                    {
                        "gender": 0,
                        "face_rect": {"x": 1, "y": 2, "width": 20, "height": 30},
                    },
                    {"gender": 1},
                ]
            },
            "/face/change-gender",
            {
                "image_url": IMAGE,
                "gender_infos": [
                    {
                        "gender": 0,
                        "face_rect": {"x": 1, "y": 2, "width": 20, "height": 30},
                    },
                    {"gender": 1},
                ],
            },
        ),
        (
            "age",
            {"age": 35},
            "/face/change-age",
            {"image_url": IMAGE, "age_infos": [{"age": 35}]},
        ),
        (
            "gender",
            {"gender": 0},
            "/face/change-gender",
            {"image_url": IMAGE, "gender_infos": [{"gender": 0}]},
        ),
        (
            "swap",
            {
                "async": True,
                "timeout": 30,
                "callback_url": "https://example.test/callback",
            },
            "/face/swap",
            {
                "source_image_url": IMAGE,
                "target_image_url": TARGET,
                "async": True,
                "timeout": 30,
                "callback_url": "https://example.test/callback",
            },
        ),
        ("cartoon", {}, "/face/cartoon", {"image_url": IMAGE}),
        (
            "liveness",
            {"face_model_version": "3.0"},
            "/face/detect-live",
            {"image_url": IMAGE, "face_model_version": "3.0"},
        ),
    ],
)
def test_native_face_action_request(monkeypatch, action, extra, path, expected) -> None:
    reply = {"task_id": "fixture-task"} if action == "swap" else {"success": True, "data": []}
    calls = mock_face_api(monkeypatch, reply)
    component = FaceTransformComponent(
        api_key=API_KEY,
        action=action,
        image_url=IMAGE,
        source_image_url=IMAGE,
        target_image_url=TARGET,
        extra_parameters=extra,
    )
    result = asyncio.run(component.run()).data
    assert len(calls) == 1
    request = calls[0]
    assert request.method == "POST"
    assert str(request.url) == f"https://api.acedata.cloud{path}"
    assert request.headers["Authorization"] == f"Bearer {API_KEY}"
    assert json.loads(request.content) == expected
    assert result["service"] == "face_transform"
    if action == "swap":
        assert result["status"] == "pending"
        assert result["task_id"] == "fixture-task"
    else:
        assert result["status"] == "succeeded"


@pytest.mark.parametrize(
    ("action", "extra", "expected_error"),
    [
        ("age", {}, "age_infos must be a non-empty list"),
        ("age", {"age_infos": [{"age": 81}]}, "numeric age from 10 to 80"),
        ("age", {"age": 30, "age_infos": [{"age": 40}]}, "legacy age field"),
        ("gender", {"gender_infos": [{"gender": True}]}, "gender 0 or 1"),
        (
            "gender",
            {"gender_infos": [{"gender": 1, "face_rect": [1, 2]}]},
            "face_rect must be an object",
        ),
        ("cartoon", {"smoothing": 10}, "Unsupported additional parameter for cartoon"),
        ("swap", {}, "requires both source and target image URLs"),
    ],
)
def test_face_rejects_bad_action_parameters_before_transport(monkeypatch, action, extra, expected_error) -> None:
    calls = mock_face_api(monkeypatch, {})
    component = FaceTransformComponent(api_key=API_KEY, action=action, image_url=IMAGE, extra_parameters=extra)
    with pytest.raises(ValueError, match=expected_error):
        asyncio.run(component.run())
    assert not calls


def test_legacy_face_form_and_default_route() -> None:
    template, _ = create_component_template(component_extractor=FaceTransformComponent())
    assert template["field_order"] == [
        "api_key",
        "action",
        "image_url",
        "source_image_url",
        "target_image_url",
        "extra_parameters",
    ]
    assert _payload(SERVICES["face_transform"], SimpleNamespace(image_url=IMAGE)) == (
        "/face/analyze",
        {"image_url": IMAGE},
        {},
    )


def test_face_access_denial_does_not_retry(monkeypatch) -> None:
    calls = mock_face_api(monkeypatch, {"error": "fixture-internal-message"}, 403)
    component = FaceTransformComponent(api_key=API_KEY, action="cartoon", image_url=IMAGE)
    with pytest.raises(AceAPIError, match="HTTP 403") as error:
        asyncio.run(component.run())
    assert len(calls) == 1
    assert calls[0].url.path == "/face/cartoon"
    assert "fixture-internal-message" not in str(error.value)
