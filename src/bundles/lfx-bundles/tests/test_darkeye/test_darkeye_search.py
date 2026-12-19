"""Unit tests for the DarkEye Search component with mocked HTTP calls.

Requests are intercepted at ``httpx.Client.request``, so the tests exercise the
real URLs, headers, pagination, record shaping and error handling of the client.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import httpx
import pytest
from lfx.custom.custom_component.component import Component
from lfx_bundles.darkeye.darkeye_common import BREACH_HOUSE_URL, HIBR_URL, RECORD_FIELDS
from lfx_bundles.darkeye.darkeye_search import DarkEyeSearchComponent

# Placeholder credentials for the mocked APIs (not real keys).
HIBR_KEY = "test-hibr-api-key-placeholder"  # pragma: allowlist secret
BH_KEY = "test-breach-house-api-key-placeholder"  # pragma: allowlist secret


def _empty_breach_house() -> dict[str, Any]:
    return {"ransomware": [], "breaches": [], "leads": [], "stealers": []}


class FakeAPI:
    """Answer each URL from a dict and record every request."""

    def __init__(self, routes: dict[str, Any]) -> None:
        self.routes = routes
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def __call__(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        self.calls.append((url, kwargs))
        answer = self.routes[str(url)]
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, httpx.Response):
            return answer
        return httpx.Response(200, json=answer, request=httpx.Request(method, url))


def _run(routes: dict[str, Any], **values: Any) -> tuple[list, FakeAPI]:
    component = DarkEyeSearchComponent()
    component.set(**{"hibr_api_key": HIBR_KEY, "breach_house_api_key": BH_KEY, **values})
    api = FakeAPI(routes)
    with patch("httpx.Client.request", side_effect=api):
        data = component.search()
    return data, api


@pytest.mark.unit
def test_input_names_do_not_shadow_component_attributes() -> None:
    shadowed = [inp.name for inp in DarkEyeSearchComponent.inputs if hasattr(Component, inp.name)]
    assert not shadowed, f"DarkEyeSearchComponent inputs shadow Component attributes: {shadowed}"


@pytest.mark.unit
def test_metadata() -> None:
    component = DarkEyeSearchComponent()
    assert component.icon == "DarkEye"
    assert "darkeye.io" in component.documentation
    for name in ("hibr_api_key", "breach_house_api_key"):
        key_input = next(inp for inp in DarkEyeSearchComponent.inputs if inp.name == name)
        assert key_input.required is False


@pytest.mark.unit
class TestDarkEyeSearch:
    def test_domain_search_merges_both_products(self) -> None:
        breach_house = _empty_breach_house()
        breach_house["stealers"] = {
            "total": 2,
            "results": [
                {"id": "s1", "name": "Logs", "website": "https://vpn.example.com/login"},
                {"id": "s2", "name": "Other", "website": "https://notexample.com"},
            ],
        }
        routes = {
            f"{HIBR_URL}/domain/example.com": {
                "sources": [
                    {
                        "id_source": "1",
                        "post_title": "Example Corp",
                        "website": "example.com",
                        "group_name": "akira",
                        "country": "US",
                        "discovered": "2026-11-01 10:00:00",
                        "leak_type": "ransomware_leak",
                        "password": "never-read",  # pragma: allowlist secret
                    },
                    {"id_source": "2", "name": "Example breach", "leak_type": "traditional_breach"},
                    {"id_source": "3", "name": "Example paste", "leak_type": "paste"},
                ],
                "has_next": False,
            },
            BREACH_HOUSE_URL: breach_house,
        }
        data, api = _run(routes, search_type="domain", query=" Example.COM. ")

        assert [(d.data["product"], d.data["category"], d.data["id"]) for d in data] == [
            ("HaveIBeenRansom", "ransomware", "1"),
            ("HaveIBeenRansom", "breach", "2"),
            ("HaveIBeenRansom", "leak", "3"),
            ("Breach House", "stealer", "s1"),
        ]
        first = data[0].data
        assert sorted(first) == sorted([*RECORD_FIELDS, "text"])
        assert first["provider"] == "DarkEye"
        assert first["group"] == "akira"
        assert first["discovered"] == "2026-11-01"
        assert data[0].text == "HaveIBeenRansom (ransomware): Example Corp"

        (hibr_url, hibr_call), (bh_url, bh_call) = api.calls
        assert hibr_url == f"{HIBR_URL}/domain/example.com"
        assert hibr_call["headers"]["Authorization"] == f"Bearer {HIBR_KEY}"
        assert bh_url == BREACH_HOUSE_URL
        assert bh_call["headers"]["Authorization"] == f"Bearer {BH_KEY}"
        assert bh_call["params"] == {"q": "example.com", "limit": 25}

    def test_email_search_keeps_only_the_exact_address(self) -> None:
        breach_house = _empty_breach_house()
        breach_house["breaches"] = [
            {"id": "b1", "name": "Dump", "description": "contains bob@example.com and others"},
            {"id": "b2", "name": "Dump 2", "description": "contains xbob@example.com"},
            {"id": "b3", "name": "Dump 3", "description": "contains bob@example.com.au"},
            {"id": "b4", "name": "Dump 4", "description": "contains a!bob@example.com and a/bob@example.com"},
        ]
        routes = {
            f"{HIBR_URL}/email/bob%40example.com": {"results": [], "pagination": {"has_next": False}},
            BREACH_HOUSE_URL: breach_house,
        }
        data, _ = _run(routes, search_type="email", query="Bob@Example.com")

        assert [d.data["id"] for d in data] == ["b1"]

    def test_hibr_pages_are_followed(self) -> None:
        base = f"{HIBR_URL}/domain/example.com"
        routes = {
            base: {"sources": [{"id_source": "1", "name": "A"}], "has_next": True},
            f"{base}/2": {"sources": [{"id_source": "2", "name": "B"}], "has_next": False},
        }
        data, api = _run(routes, search_type="domain", query="example.com", breach_house_api_key="")

        assert [d.data["id"] for d in data] == ["1", "2"]
        assert [url for url, _ in api.calls] == [base, f"{base}/2"]

    def test_product_without_a_key_is_not_called(self) -> None:
        data, api = _run({BREACH_HOUSE_URL: _empty_breach_house()}, query="bob@example.com", hibr_api_key="")

        assert data == []
        assert [url for url, _ in api.calls] == [BREACH_HOUSE_URL]

    def test_no_key_makes_no_request(self) -> None:
        data, api = _run({}, query="bob@example.com", hibr_api_key="", breach_house_api_key="  ")

        assert api.calls == []
        assert "API key" in data[0].data["error"]

    @pytest.mark.parametrize(
        ("search_type", "query"), [("email", "not-an-email"), ("email", "a@bob@example.com"), ("domain", "localhost")]
    )
    def test_invalid_query_makes_no_request(self, search_type: str, query: str) -> None:
        data, api = _run({}, search_type=search_type, query=query)

        assert api.calls == []
        assert data[0].data["error"].startswith("Enter")

    def test_one_failed_product_adds_an_error_row(self) -> None:
        routes = {
            f"{HIBR_URL}/domain/example.com": {"sources": [{"id_source": "1", "name": "A"}], "has_next": False},
            BREACH_HOUSE_URL: httpx.Response(401, json={"error": "bad key"}, request=httpx.Request("GET", "x")),
        }
        data, _ = _run(routes, search_type="domain", query="example.com")

        assert data[0].data["id"] == "1"
        assert data[1].data == {
            "provider": "DarkEye",
            "product": "Breach House",
            "error": "HTTP 401 (check the API key and plan)",
            "text": "Breach House failed: HTTP 401 (check the API key and plan)",
        }

    def test_every_product_failing_is_an_error(self) -> None:
        routes = {
            f"{HIBR_URL}/domain/example.com": httpx.ReadTimeout("slow"),
            BREACH_HOUSE_URL: httpx.ConnectError(f"refused {BH_KEY}"),
        }
        data, _ = _run(routes, search_type="domain", query="example.com")

        error = data[0].data["error"]
        assert len(data) == 1
        assert "HaveIBeenRansom: the request timed out" in error
        assert "Breach House: the request failed (ConnectError)" in error
        assert BH_KEY not in error

    def test_redirect_and_unexpected_body_are_errors(self) -> None:
        routes = {
            f"{HIBR_URL}/domain/example.com": httpx.Response(
                302, headers={"Location": "https://other.example"}, request=httpx.Request("GET", "x")
            ),
            BREACH_HOUSE_URL: {"ransomware": "oops"},
        }
        data, _ = _run(routes, search_type="domain", query="example.com")

        error = data[0].data["error"]
        assert "HaveIBeenRansom: HTTP 302" in error
        assert "Breach House: unexpected response" in error

    def test_max_records_caps_each_product(self) -> None:
        sources = [{"id_source": str(i), "name": f"N{i}"} for i in range(5)]
        routes = {f"{HIBR_URL}/domain/example.com": {"sources": sources, "has_next": False}}
        component = DarkEyeSearchComponent()
        component.set(hibr_api_key=HIBR_KEY, search_type="domain", query="example.com", max_records=2)
        with patch("httpx.Client.request", side_effect=FakeAPI(routes)):
            data = component.search()

        assert [d.data["id"] for d in data] == ["0", "1"]
        assert "more records may exist" in component.status

    def test_dataframe_output_has_one_row_per_record(self) -> None:
        routes = {
            f"{HIBR_URL}/email/bob%40example.com": {
                "sources": [{"id_source": "1", "name": "A"}, {"id_source": "2", "name": "B"}],
                "has_next": False,
            },
        }
        component = DarkEyeSearchComponent()
        component.set(hibr_api_key=HIBR_KEY, query="bob@example.com")
        with patch("httpx.Client.request", side_effect=FakeAPI(routes)):
            frame = component.search_dataframe()

        assert len(frame) == 2
        assert list(frame["product"]) == ["HaveIBeenRansom", "HaveIBeenRansom"]

    @pytest.mark.parametrize(("count", "expected"), [(1, "1 record for"), (2, "2 records for")])
    def test_status_counts_records(self, count: int, expected: str) -> None:
        sources = [{"id_source": str(i), "name": f"N{i}"} for i in range(count)]
        routes = {f"{HIBR_URL}/domain/example.com": {"sources": sources, "has_next": False}}
        component = DarkEyeSearchComponent()
        component.set(hibr_api_key=HIBR_KEY, search_type="domain", query="example.com")
        with patch("httpx.Client.request", side_effect=FakeAPI(routes)):
            component.search()

        assert component.status == f"{expected} example.com from HaveIBeenRansom"
