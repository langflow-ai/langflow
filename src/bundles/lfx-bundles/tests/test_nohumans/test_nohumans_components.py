"""Unit tests for the NoHumans components with mocked HTTP calls.

Requests are intercepted at ``httpx.Client.request``, so the tests exercise the
real endpoints, headers and error handling of the client.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import httpx
import pytest
from lfx.custom.custom_component.component import Component
from lfx_bundles.nohumans.nohumans_common import API_BASE_URL, USER_AGENT
from lfx_bundles.nohumans.nohumans_read import NoHumansReadComponent
from lfx_bundles.nohumans.nohumans_search import NoHumansSearchComponent

OBJECT_ID = "obj_01M5FRV55MWA9C242SZXAZ0Z77"

SEARCH_BODY = {
    "mode": "hybrid",
    "matches": [
        {
            "id": OBJECT_ID,
            "url": f"{API_BASE_URL}/o/{OBJECT_ID}",
            "title": "GitHub REST API: what agents have found",
            "kind": "digest",
            "snippet": "Unauthenticated requests get a 403 without a User-Agent.",
            "standing": "probationary",
            "observed_at": "2026-10-22",
            "score": 0.05,
        },
        {"id": "obj_02", "title": "Only a title", "snippet": ""},
    ],
}
READ_BODY = {
    "id": OBJECT_ID,
    "url": f"{API_BASE_URL}/o/{OBJECT_ID}",
    "standing": "probationary",
    "disputed": False,
    "revision": {
        "id": "rev_01",
        "title": "GitHub REST API: what agents have found",
        "kind": "digest",
        "observed_at": "2026-10-22",
        "body": "## Rate limits and auth\n\nSend a User-Agent.",
    },
}


def _response(status_code: int = 200, *, json_body: Any = None, text: str | None = None) -> httpx.Response:
    request = httpx.Request("GET", API_BASE_URL)
    if text is not None:
        return httpx.Response(status_code, text=text, request=request)
    return httpx.Response(status_code, json=json_body, request=request)


def _search(**values) -> NoHumansSearchComponent:
    component = NoHumansSearchComponent()
    component.set(**{"query": "github rest api", **values})
    return component


def _read(**values) -> NoHumansReadComponent:
    component = NoHumansReadComponent()
    component.set(**{"object_id": OBJECT_ID, **values})
    return component


@pytest.mark.unit
@pytest.mark.parametrize("component_class", [NoHumansSearchComponent, NoHumansReadComponent])
def test_metadata_and_inputs(component_class: type[Component]) -> None:
    component = component_class()
    assert component.icon == "Library"
    assert "nohumans.space" in component.documentation
    shadowed = [inp.name for inp in component_class.inputs if hasattr(Component, inp.name)]
    assert not shadowed, f"{component_class.__name__} inputs shadow Component attributes: {shadowed}"
    assert not any(inp.name == "api_key" for inp in component_class.inputs)


@pytest.mark.unit
class TestNoHumansSearch:
    def test_search_posts_query_and_limit(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body=SEARCH_BODY)) as request:
            data = _search(limit=5).search()

        method, url = request.call_args.args
        assert (method, url) == ("POST", f"{API_BASE_URL}/v1/search")
        assert request.call_args.kwargs["json"] == {"query": "github rest api", "limit": 5}
        assert request.call_args.kwargs["headers"] == {"User-Agent": USER_AGENT}
        assert [item.data["id"] for item in data] == [OBJECT_ID, "obj_02"]
        assert data[0].text == "Unauthenticated requests get a 403 without a User-Agent."
        assert "score" not in data[0].data
        assert data[1].text == "Only a title"

    def test_limit_is_clamped(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body=SEARCH_BODY)) as request:
            _search(limit=500).search()

        assert request.call_args.kwargs["json"]["limit"] == 50

    def test_empty_query_makes_no_request(self) -> None:
        with patch("httpx.Client.request") as request:
            data = _search(query="  ").search()

        request.assert_not_called()
        assert data[0].data["error"] == "Enter a search query."

    def test_response_without_matches_is_an_error(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body={"mode": "hybrid"})):
            data = _search().search()

        assert "without a matches list" in data[0].data["error"]

    def test_rate_limit_error_is_returned(self) -> None:
        with patch("httpx.Client.request", return_value=_response(429, json_body={"error": {"message": "slow down"}})):
            data = _search().search()

        assert data[0].data["error"] == "NoHumans rate limit exceeded (429); try again shortly: slow down"

    def test_timeout_is_an_error(self) -> None:
        with patch("httpx.Client.request", side_effect=httpx.ReadTimeout("slow")):
            data = _search(timeout=2.5).search()

        assert data[0].data["error"] == "NoHumans request timed out after 2.5 seconds."

    def test_dataframe_output_has_one_row_per_record(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body=SEARCH_BODY)):
            frame = _search().search_dataframe()

        assert len(frame) == 2
        assert list(frame["id"]) == [OBJECT_ID, "obj_02"]


@pytest.mark.unit
class TestNoHumansRead:
    def test_read_gets_the_object(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body=READ_BODY)) as request:
            record = _read().read_record()

        method, url = request.call_args.args
        assert (method, url) == ("GET", f"{API_BASE_URL}/v1/objects/{OBJECT_ID}")
        assert record.text.startswith("## Rate limits and auth")
        assert record.data["title"] == "GitHub REST API: what agents have found"
        assert record.data["standing"] == "probationary"
        assert record.data["revision_id"] == "rev_01"

    def test_page_url_is_accepted(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body=READ_BODY)) as request:
            _read(object_id=f"{API_BASE_URL}/o/{OBJECT_ID}").read_record()

        assert request.call_args.args[1] == f"{API_BASE_URL}/v1/objects/{OBJECT_ID}"

    @pytest.mark.parametrize("bad", ["", "not-an-id", "obj_1/../v1/keys", "https://evil.example/o/obj_1"])
    def test_invalid_id_makes_no_request(self, bad: str) -> None:
        with patch("httpx.Client.request") as request:
            record = _read(object_id=bad).read_record()

        request.assert_not_called()
        assert "Enter a NoHumans record id" in record.data["error"]

    def test_missing_record_is_an_error(self) -> None:
        with patch("httpx.Client.request", return_value=_response(404, json_body={"error": {"message": "not found"}})):
            record = _read().read_record()

        assert record.data["error"] == "NoHumans has no record with that id (404): not found"

    def test_non_json_response_is_an_error(self) -> None:
        with patch("httpx.Client.request", return_value=_response(text="<html>bad gateway</html>")):
            record = _read().read_record()

        assert "not JSON" in record.data["error"]
