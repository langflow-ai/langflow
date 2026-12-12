"""Unit tests for the Importly components with mocked HTTP calls.

Requests are intercepted at ``httpx.AsyncClient.post`` and ``httpx.AsyncClient.get``,
so the tests exercise the real paths, headers, bodies, polling and error handling
of the client.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import httpx
import pytest
from lfx.custom.custom_component.component import Component
from lfx_bundles.importly import importly_common
from lfx_bundles.importly.importly_common import API_BASE_URL
from lfx_bundles.importly.importly_download import ImportlyDownloadComponent
from lfx_bundles.importly.importly_metadata import ImportlyMetadataComponent
from lfx_bundles.importly.importly_transcribe import ImportlyTranscribeComponent

# Placeholder credential for the mocked API (not a real key).
API_KEY = "imp_test_placeholder_key"  # pragma: allowlist secret
VIDEO_URL = "https://www.youtube.com/watch?v=jNQXAC9IVRw"
JOB_ID = "6c91f841-1fd2-4d63-b439-ac2a1168ab6b"

ALL_COMPONENTS = [ImportlyTranscribeComponent, ImportlyDownloadComponent, ImportlyMetadataComponent]

TRANSCRIPT_RESULT = {
    "text": "All right, so here we are, in front of the elephants",
    "source": "platform_captions",
    "language": "en",
    "duration": 19,
    "data": {"segments": [{"start": 1.2, "end": 3.36, "text": "All right, so here we are, in front of the elephants"}]},
    "costInDollars": 0.003,
}
IMPORT_RESULT = {
    "mediaUrl": "https://media.importly.io/files/abc.mp4",
    "fileSizeBytes": 1234,
    "videoCodec": "h264",
    "costInDollars": 0.01,
}
METADATA_RESULT = {"title": "Me at the zoo", "duration": 19, "thumbnail": "https://i.ytimg.com/vi/x/hq.jpg"}


def _response(status_code: int = 200, *, data: Any = None, json_body: Any = None, text: str | None = None):
    request = httpx.Request("POST", API_BASE_URL)
    if text is not None:
        return httpx.Response(status_code, text=text, request=request)
    if json_body is None:
        json_body = {"success": True, "data": data}
    return httpx.Response(status_code, json=json_body, request=request)


def _job(status: str, result: dict[str, Any] | None = None, **extra) -> httpx.Response:
    data = {"jobId": JOB_ID, "status": status, **extra}
    if result is not None:
        data["result"] = result
    return _response(data=data)


def _make(component_class: type[Component], **values) -> Any:
    component = component_class()
    component.set(**{"api_key": API_KEY, "url": VIDEO_URL, **values})
    return component


@pytest.fixture(autouse=True)
def no_poll_delay(monkeypatch):
    monkeypatch.setattr(importly_common, "JOB_POLL_SECONDS", 0)


@pytest.mark.unit
@pytest.mark.parametrize("component_class", ALL_COMPONENTS)
class TestMetadata:
    def test_inputs_do_not_shadow_component_attributes(self, component_class) -> None:
        shadowed = [inp.name for inp in component_class.inputs if hasattr(Component, inp.name)]
        assert not shadowed, f"{component_class.__name__} inputs shadow Component attributes: {shadowed}"

    def test_metadata_and_required_key(self, component_class) -> None:
        component = component_class()
        assert component.icon == importly_common.ICON
        assert "importly.io" in component.documentation
        api_key = next(inp for inp in component_class.inputs if inp.name == "api_key")
        assert api_key.required is True
        url = next(inp for inp in component_class.inputs if inp.name == "url")
        assert url.tool_mode is True


@pytest.mark.unit
class TestTranscribe:
    async def test_returns_text_and_segments_and_sends_bearer_key(self) -> None:
        with patch("httpx.AsyncClient.post", return_value=_job("completed", TRANSCRIPT_RESULT)) as post:
            result = await _make(ImportlyTranscribeComponent).get_transcript()

        assert post.call_args.args[0] == f"{API_BASE_URL}/transcribe"
        assert post.call_args.kwargs["headers"]["Authorization"] == f"Bearer {API_KEY}"
        assert post.call_args.kwargs["json"] == {"url": VIDEO_URL, "mode": "auto", "wait": 60}
        assert result.text == TRANSCRIPT_RESULT["text"]
        assert result.data["segments"][0]["start"] == 1.2
        assert result.data["source"] == "platform_captions"
        assert result.data["job_id"] == JOB_ID

    async def test_sends_mode_language_and_cost_cap_when_set(self) -> None:
        with patch("httpx.AsyncClient.post", return_value=_job("completed", TRANSCRIPT_RESULT)) as post:
            await _make(ImportlyTranscribeComponent, mode="ai", language=" es ", max_cost_dollars=0.5).get_transcript()

        assert post.call_args.kwargs["json"] == {
            "url": VIDEO_URL,
            "mode": "ai",
            "language": "es",
            "maxCostDollars": 0.5,
            "wait": 60,
        }

    async def test_polls_status_until_completed(self) -> None:
        polls = [_job("running"), _job("completed", TRANSCRIPT_RESULT)]
        with (
            patch("httpx.AsyncClient.post", return_value=_job("queued")),
            patch("httpx.AsyncClient.get", side_effect=polls) as get,
        ):
            result = await _make(ImportlyTranscribeComponent).get_transcript()

        assert get.call_count == 2
        assert get.call_args.args[0] == f"{API_BASE_URL}/transcribe/status"
        assert get.call_args.kwargs["params"] == {"id": JOB_ID}
        assert result.text == TRANSCRIPT_RESULT["text"]

    async def test_request_timeout_covers_the_inline_wait(self) -> None:
        with (
            patch("httpx.AsyncClient.post", return_value=_job("completed", TRANSCRIPT_RESULT)),
            patch("httpx.AsyncClient", wraps=httpx.AsyncClient) as client,
        ):
            await _make(ImportlyTranscribeComponent).get_transcript()

        assert client.call_args.kwargs["timeout"] > 60


@pytest.mark.unit
class TestDownload:
    async def test_video_returns_file_link(self) -> None:
        with patch("httpx.AsyncClient.post", return_value=_job("completed", IMPORT_RESULT)) as post:
            result = await _make(ImportlyDownloadComponent, video_quality="1080p").download()

        assert post.call_args.args[0] == f"{API_BASE_URL}/import"
        assert post.call_args.kwargs["json"] == {"url": VIDEO_URL, "includeVideo": True, "videoQuality": "1080p"}
        assert result.text == IMPORT_RESULT["mediaUrl"]
        assert result.data["fileSizeBytes"] == 1234

    async def test_audio_only_sends_audio_format_and_no_video_quality(self) -> None:
        with patch("httpx.AsyncClient.post", return_value=_job("completed", IMPORT_RESULT)) as post:
            await _make(ImportlyDownloadComponent, audio_only=True, audio_format="m4a", max_cost_dollars=0.1).download()

        assert post.call_args.kwargs["json"] == {
            "url": VIDEO_URL,
            "includeVideo": False,
            "audioFormat": "m4a",
            "maxCostDollars": 0.1,
        }


@pytest.mark.unit
class TestMetadataComponent:
    @pytest.mark.parametrize(("full", "path"), [(False, "/metadata/basic"), (True, "/metadata")])
    async def test_uses_basic_or_full_endpoint(self, full, path) -> None:
        polls = [_job("completed", METADATA_RESULT)]
        with (
            patch("httpx.AsyncClient.post", return_value=_job("queued")) as post,
            patch("httpx.AsyncClient.get", side_effect=polls) as get,
        ):
            result = await _make(ImportlyMetadataComponent, full=full).get_metadata()

        assert post.call_args.args[0] == f"{API_BASE_URL}{path}"
        assert post.call_args.kwargs["json"] == {"url": VIDEO_URL}
        assert get.call_args.args[0] == f"{API_BASE_URL}{path}/status"
        assert result.text == "Me at the zoo"
        assert result.data["duration"] == 19


@pytest.mark.unit
class TestErrors:
    async def test_missing_key_is_reported_without_a_request(self) -> None:
        with patch("httpx.AsyncClient.post") as post:
            result = await _make(ImportlyMetadataComponent, api_key="").get_metadata()

        post.assert_not_called()
        assert "Enter an Importly API key" in result.data["error"]

    @pytest.mark.parametrize("url", ["", "not a url", "ftp://example.com/a.mp4", "http://[::1"])
    async def test_invalid_url_is_reported_without_a_request(self, url) -> None:
        with patch("httpx.AsyncClient.post") as post:
            result = await _make(ImportlyDownloadComponent, url=url).download()

        post.assert_not_called()
        assert "absolute http(s) media URL" in result.data["error"]

    async def test_failed_job_reports_code_message_and_docs(self) -> None:
        failed = _job(
            "failed",
            message="Source video is unavailable: the link returned HTTP 404 Not Found.",
            code="VIDEO_UNAVAILABLE",
            documentationUrl="https://www.importly.io/docs/errors/media-unavailable",
        )
        with patch("httpx.AsyncClient.post", return_value=failed):
            result = await _make(ImportlyMetadataComponent).get_metadata()

        error = result.data["error"]
        assert "VIDEO_UNAVAILABLE" in error
        assert "HTTP 404" in error
        assert "docs/errors/media-unavailable" in error

    @pytest.mark.parametrize(
        ("status_code", "body", "expected"),
        [
            (401, {"success": False, "error": "Invalid API key", "code": "UNAUTHORIZED"}, "rejected the API key"),
            (402, {"success": False, "error": "Insufficient balance", "code": "INSUFFICIENT_BALANCE"}, "out of credit"),
            (400, {"success": False, "error": "Invalid URL format", "code": "INVALID_URL"}, "INVALID_URL"),
            (500, None, "Importly API error (500)"),
        ],
    )
    async def test_http_errors_are_reported(self, status_code, body, expected) -> None:
        response = _response(status_code, json_body=body) if body else _response(status_code, text="oops")
        with patch("httpx.AsyncClient.post", return_value=response):
            result = await _make(ImportlyTranscribeComponent).get_transcript()

        assert expected in result.data["error"]

    async def test_api_key_is_redacted_from_transport_errors(self) -> None:
        error = httpx.ConnectError(f"connection failed for {API_KEY}")
        with patch("httpx.AsyncClient.post", side_effect=error):
            result = await _make(ImportlyTranscribeComponent).get_transcript()

        assert API_KEY not in result.data["error"]
        assert "Could not reach the Importly API" in result.data["error"]

    async def test_job_still_running_after_the_wait_is_reported(self) -> None:
        with (
            patch("httpx.AsyncClient.post", return_value=_job("queued")),
            patch("httpx.AsyncClient.get", side_effect=lambda *_a, **_k: _job("running")),
        ):
            result = await _make(ImportlyDownloadComponent, wait_seconds=1).download()

        assert f"still working on this request (job {JOB_ID})" in result.data["error"]

    async def test_queued_job_without_id_is_an_error(self) -> None:
        with patch("httpx.AsyncClient.post", return_value=_response(data={"status": "queued"})):
            result = await _make(ImportlyMetadataComponent).get_metadata()

        assert "without a job id" in result.data["error"]
