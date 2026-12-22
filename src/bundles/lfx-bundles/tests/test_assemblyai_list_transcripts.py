"""List Transcripts sends Created On as the plain string the input holds."""

from __future__ import annotations

import httpx
import pytest
import respx
from lfx_bundles.assemblyai.assemblyai_list_transcripts import AssemblyAIListTranscripts

PAGE = {
    "page_details": {
        "current_url": "https://api.assemblyai.com/v2/transcript",
        "limit": 10,
        "result_count": 0,
        "prev_url": None,
        "next_url": None,
    },
    "transcripts": [],
}


@pytest.fixture
def transcript_route():
    with respx.mock(assert_all_called=False) as router:
        yield router.get("https://api.assemblyai.com/v2/transcript").mock(return_value=httpx.Response(200, json=PAGE))


def test_should_send_created_on_when_set(transcript_route):
    result = AssemblyAIListTranscripts(api_key="k", created_on="2024-01-01", limit=10).list_transcripts()

    assert result == []
    assert transcript_route.calls.last.request.url.params["created_on"] == "2024-01-01"


@pytest.mark.parametrize("created_on", ["", None])
def test_should_omit_created_on_when_empty(transcript_route, created_on):
    AssemblyAIListTranscripts(api_key="k", created_on=created_on, limit=10).list_transcripts()

    assert "created_on" not in transcript_route.calls.last.request.url.params


def test_should_return_error_data_when_api_fails():
    with respx.mock() as router:
        router.get("https://api.assemblyai.com/v2/transcript").mock(
            return_value=httpx.Response(401, json={"error": "Invalid API key"})
        )
        result = AssemblyAIListTranscripts(api_key="k", created_on="2024-01-01", limit=10).list_transcripts()

    assert "Invalid API key" in result[0].data["error"]
