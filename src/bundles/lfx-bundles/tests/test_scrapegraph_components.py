"""The ScrapeGraph components run against the scrapegraph-py 1.x Client the bundle pins.

scrapegraph-py 2.0 removed ``Client``, so an uncapped pin made all three components fail with an
ImportError. These tests use the real 1.x Client and stub only the HTTP adapter.
"""

from __future__ import annotations

import json

import pytest
import requests
from lfx_bundles.scrapegraph.scrapegraph_markdownify_api import ScrapeGraphMarkdownifyApi
from lfx_bundles.scrapegraph.scrapegraph_search_api import ScrapeGraphSearchApi
from lfx_bundles.scrapegraph.scrapegraph_smart_scraper_api import ScrapeGraphSmartScraperApi

API_KEY = "sgai-12345678-1234-1234-1234-123456789abc"  # pragma: allowlist secret


@pytest.fixture
def sent_requests(monkeypatch) -> list[requests.PreparedRequest]:
    sent: list[requests.PreparedRequest] = []

    def fake_send(_adapter, request, **_kwargs):
        sent.append(request)
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps({"request_id": "r1", "status": "completed", "result": {"ok": 1}}).encode()
        response.headers["Content-Type"] = "application/json"
        response.request, response.url = request, request.url
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", fake_send)
    return sent


@pytest.mark.parametrize(
    ("component", "method", "endpoint", "expected_body"),
    [
        (
            ScrapeGraphSmartScraperApi(api_key=API_KEY, url="https://example.com", prompt="titles"),
            "scrape",
            "/v1/smartscraper",
            {"website_url": "https://example.com", "user_prompt": "titles"},
        ),
        (
            ScrapeGraphSearchApi(api_key=API_KEY, user_prompt="news"),
            "search",
            "/v1/searchscraper",
            {"user_prompt": "news"},
        ),
        (
            ScrapeGraphMarkdownifyApi(api_key=API_KEY, url="https://example.com"),
            "scrape",
            "/v1/markdownify",
            {"website_url": "https://example.com"},
        ),
    ],
)
def test_should_call_scrapegraph_api_when_component_runs(sent_requests, component, method, endpoint, expected_body):
    result = getattr(component, method)()

    assert result.data["result"] == {"ok": 1}
    request = sent_requests[-1]
    assert request.method == "POST"
    assert request.url.endswith(endpoint)
    assert expected_body.items() <= json.loads(request.body).items()


def test_should_reject_malformed_api_key_before_any_request(sent_requests):
    with pytest.raises(ValueError, match="sgai-"):
        ScrapeGraphSmartScraperApi(api_key="not-a-key", url="https://example.com", prompt="p").scrape()
    assert sent_requests == []
