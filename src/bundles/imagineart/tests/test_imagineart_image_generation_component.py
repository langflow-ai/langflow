"""Unit tests for the ImagineArt Image Generation extension bundle (``lfx-imagineart``).

The component submits a generation and polls for it with ``httpx``; the
tests patch ``httpx.post`` / ``httpx.get`` at the component module to
return real ``httpx.Response`` objects, so no network access is required.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import httpx
import pytest
from lfx_imagineart import ImagineArtImageGenerationComponent

MODULE = "lfx_imagineart.components.imagineart.imagineart_image_generation"
GENERATE_URL = "https://api.imagine.art/v1/image/generate"
STATUS_URL = "https://api.imagine.art/v1/generations/gen-123/status"

SUBMITTED = {"data": {"id": "gen-123", "status": "pending"}}
COMPLETED = {
    "data": {
        "id": "gen-123",
        "status": "completed",
        "images": [{"url": "https://cdn.example.com/cat.png"}],
    }
}


def _response(status_code: int = 200, url: str = GENERATE_URL, **kwargs) -> httpx.Response:
    return httpx.Response(status_code, request=httpx.Request("POST", url), **kwargs)


@pytest.fixture
def component() -> ImagineArtImageGenerationComponent:
    c = ImagineArtImageGenerationComponent()
    c.prompt = "a cat wearing a hat"
    c.imagineart_api_key = "test-key"  # pragma: allowlist secret
    c.model_name = "imagineart-2.0"
    c.aspect_ratio = "16:9"
    c.timeout_seconds = 600
    return c


def test_component_metadata():
    """Class name must stay stable for saved flows."""
    assert ImagineArtImageGenerationComponent.__name__ == "ImagineArtImageGenerationComponent"


def test_missing_api_key_raises_without_request(component):
    component.imagineart_api_key = ""
    with patch(f"{MODULE}.httpx.post") as mock_post, pytest.raises(ValueError, match="API key is required"):
        component.imagineart_generate_image()
    mock_post.assert_not_called()


def test_empty_prompt_raises_without_request(component):
    component.prompt = "   "
    with patch(f"{MODULE}.httpx.post") as mock_post, pytest.raises(ValueError, match="non-empty prompt"):
        component.imagineart_generate_image()
    mock_post.assert_not_called()


def test_generate_image_submits_and_polls_until_completed(component):
    mock_post = MagicMock(return_value=_response(202, json=SUBMITTED))
    mock_get = MagicMock(
        side_effect=[
            _response(200, url=STATUS_URL, json={"data": {"id": "gen-123", "status": "processing"}}),
            _response(200, url=STATUS_URL, json=COMPLETED),
        ]
    )
    with (
        patch(f"{MODULE}.httpx.post", mock_post),
        patch(f"{MODULE}.httpx.get", mock_get),
        patch(f"{MODULE}.time.sleep") as mock_sleep,
    ):
        result = component.imagineart_generate_image()

    assert mock_post.call_args.args[0] == GENERATE_URL
    headers = mock_post.call_args.kwargs["headers"]
    assert headers["Authorization"] == "Bearer test-key"  # pragma: allowlist secret
    assert headers["User-Agent"] == "langflow-imagineart-bundle"
    assert mock_post.call_args.kwargs["json"] == {
        "model": "imagineart-2.0",
        "input": {"prompt": "a cat wearing a hat", "aspect_ratio": "16:9"},
    }
    assert mock_get.call_count == 2
    assert mock_get.call_args.args[0] == STATUS_URL
    mock_sleep.assert_called_once_with(3)
    assert result.data["image_url"] == "https://cdn.example.com/cat.png"
    assert result.data["image_urls"] == ["https://cdn.example.com/cat.png"]
    assert result.data["generation_id"] == "gen-123"
    assert result.data["model"] == "imagineart-2.0"
    assert result.text == "https://cdn.example.com/cat.png"


def test_submit_error_surfaces_api_message(component):
    payload = {"error": {"code": "invalid_api_key", "message": "The API key is wrong or revoked."}}
    mock_post = MagicMock(return_value=_response(401, json=payload))
    with (
        patch(f"{MODULE}.httpx.post", mock_post),
        pytest.raises(ValueError, match=r"ImagineArt error 401: The API key is wrong or revoked\."),
    ):
        component.imagineart_generate_image()


def test_submit_without_generation_id_raises(component):
    mock_post = MagicMock(return_value=_response(202, json={"data": {"status": "pending"}}))
    with patch(f"{MODULE}.httpx.post", mock_post), pytest.raises(ValueError, match="no generation id"):
        component.imagineart_generate_image()


def test_failed_generation_surfaces_api_error(component):
    mock_post = MagicMock(return_value=_response(202, json=SUBMITTED))
    failed = {"data": {"id": "gen-123", "status": "failed", "error": "Prompt was rejected."}}
    mock_get = MagicMock(return_value=_response(200, url=STATUS_URL, json=failed))
    with (
        patch(f"{MODULE}.httpx.post", mock_post),
        patch(f"{MODULE}.httpx.get", mock_get),
        pytest.raises(ValueError, match=r"Prompt was rejected\."),
    ):
        component.imagineart_generate_image()


def test_completed_without_images_raises(component):
    mock_post = MagicMock(return_value=_response(202, json=SUBMITTED))
    empty = {"data": {"id": "gen-123", "status": "completed", "images": []}}
    mock_get = MagicMock(return_value=_response(200, url=STATUS_URL, json=empty))
    with (
        patch(f"{MODULE}.httpx.post", mock_post),
        patch(f"{MODULE}.httpx.get", mock_get),
        pytest.raises(ValueError, match="returned no image"),
    ):
        component.imagineart_generate_image()


def test_poll_retries_transient_failures(component):
    mock_post = MagicMock(return_value=_response(202, json=SUBMITTED))
    mock_get = MagicMock(
        side_effect=[
            httpx.ConnectError("boom", request=httpx.Request("GET", STATUS_URL)),
            _response(503, url=STATUS_URL, json={"error": "busy"}),
            _response(200, url=STATUS_URL, json=COMPLETED),
        ]
    )
    with (
        patch(f"{MODULE}.httpx.post", mock_post),
        patch(f"{MODULE}.httpx.get", mock_get),
        patch(f"{MODULE}.time.sleep"),
    ):
        result = component.imagineart_generate_image()
    assert result.data["image_url"] == "https://cdn.example.com/cat.png"


def test_poll_gives_up_after_repeated_failures(component):
    mock_post = MagicMock(return_value=_response(202, json=SUBMITTED))
    mock_get = MagicMock(return_value=_response(503, url=STATUS_URL, json={"error": "busy"}))
    with (
        patch(f"{MODULE}.httpx.post", mock_post),
        patch(f"{MODULE}.httpx.get", mock_get),
        patch(f"{MODULE}.time.sleep"),
        pytest.raises(ValueError, match="Lost the connection"),
    ):
        component.imagineart_generate_image()
    assert mock_get.call_count == 6


@pytest.mark.asyncio
async def test_tool_mode_exposes_an_imagineart_specific_tool():
    component = ImagineArtImageGenerationComponent(imagineart_api_key="test-key")  # pragma: allowlist secret
    tools = await component.to_toolkit()
    assert [tool.name for tool in tools] == ["imagineart_generate_image"]


def test_poll_honours_retry_after_on_rate_limit(component):
    mock_post = MagicMock(return_value=_response(202, json=SUBMITTED))
    mock_get = MagicMock(
        side_effect=[
            _response(429, url=STATUS_URL, headers={"Retry-After": "30"}, json={"error": "slow down"}),
            _response(200, url=STATUS_URL, json=COMPLETED),
        ]
    )
    with (
        patch(f"{MODULE}.httpx.post", mock_post),
        patch(f"{MODULE}.httpx.get", mock_get),
        patch(f"{MODULE}.time.sleep") as mock_sleep,
    ):
        result = component.imagineart_generate_image()
    mock_sleep.assert_called_once_with(30.0)
    assert result.data["image_url"] == "https://cdn.example.com/cat.png"
