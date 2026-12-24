"""Unit tests for the AnySearch bundle components with mocked HTTP calls."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from lfx.custom.custom_component.component import Component
from lfx_bundles.anysearch import (
    AnySearchBatchSearchComponent,
    AnySearchDirectoryComponent,
    AnySearchExtractComponent,
    AnySearchSearchComponent,
    anysearch_client,
)

API_KEY = "test-anysearch-api-key-placeholder"  # pragma: allowlist secret
ALL_COMPONENTS = [
    AnySearchSearchComponent,
    AnySearchDirectoryComponent,
    AnySearchBatchSearchComponent,
    AnySearchExtractComponent,
]


@pytest.fixture(autouse=True)
def _reset_anysearch_state(monkeypatch):
    monkeypatch.delenv("ANYSEARCH_API_KEY", raising=False)
    anysearch_client.clear_directory_cache()


def _response(status_code: int = 200, *, json_body: Any = None, text: str | None = None) -> httpx.Response:
    request = httpx.Request("GET", anysearch_client.API_BASE_URL)
    if text is not None:
        return httpx.Response(status_code, text=text, request=request)
    return httpx.Response(status_code, json=json_body, request=request)


def _json_response(payload: dict, status_code: int = 200) -> httpx.Response:
    return _response(status_code, json_body=payload)


def _search_response(results: list[dict], request_id: str = "req-search") -> httpx.Response:
    return _json_response({"code": 0, "message": "success", "request_id": request_id, "data": {"results": results}})


def _sub_domains_payload() -> dict:
    return {
        "code": 0,
        "request_id": "req-subdomains",
        "data": {
            "domains": [
                {
                    "domain": "finance",
                    "description": "Financial data",
                    "sub_domains": [
                        {
                            "sub_domain": "finance.fundamental",
                            "description": "Company fundamentals",
                            "params": {
                                "market": {"description": "Market", "required": True, "sort_order": 1},
                                "symbol": {"description": "Ticker", "required": True, "sort_order": 2},
                                "type": {"description": "Report type", "required": True, "sort_order": 3},
                                "aggregation": {
                                    "description": "Optional aggregation",
                                    "required": False,
                                    "sort_order": 4,
                                },
                            },
                        }
                    ],
                }
            ]
        },
    }


@pytest.mark.unit
@pytest.mark.parametrize("component_class", ALL_COMPONENTS)
def test_input_names_do_not_shadow_component_attributes(component_class: type[Component]) -> None:
    shadowed = [inp.name for inp in component_class.inputs if inp.name is not None and hasattr(Component, inp.name)]
    assert not shadowed, f"{component_class.__name__} inputs shadow Component attributes: {shadowed}"


@pytest.mark.unit
@pytest.mark.parametrize("component_class", ALL_COMPONENTS)
def test_metadata(component_class: type[Component]) -> None:
    component = component_class()
    assert component.documentation
    api_key = next(inp for inp in component_class.inputs if inp.name == "api_key")
    assert api_key.required is False


@pytest.mark.unit
class TestAnySearchSearch:
    async def test_general_search_maps_fields_and_is_anonymous_by_default(self) -> None:
        response = _search_response(
            [
                {
                    "title": "Result one",
                    "url": "https://example.com/one",
                    "snippet": "Snippet one",
                    "content": "Content one",
                }
            ]
        )
        component = AnySearchSearchComponent()
        component.query = "hello world"
        component.max_results = 3
        with patch("httpx.AsyncClient.request", new_callable=AsyncMock, return_value=response) as request:
            result = await component.perform_search()

        assert len(result) == 1
        row = result.iloc[0]
        assert row["title"] == "Result one"
        assert row["url"] == "https://example.com/one"
        assert row["snippet"] == "Snippet one"
        assert row["content"] == "Content one"
        assert component.status is not None
        assert "req-search" in component.status

        method, url = request.call_args.args
        assert method == "POST"
        assert url == f"{anysearch_client.API_BASE_URL}/v1/search"
        assert request.call_args.kwargs["json"] == {"query": "hello world", "max_results": 3}
        headers = request.call_args.kwargs["headers"]
        assert "Authorization" not in headers
        assert headers["X-Anysearch-Client"].startswith("langflow/")

    async def test_api_key_is_optional_and_sent_as_bearer_when_configured(self, monkeypatch) -> None:
        component = AnySearchSearchComponent()
        component.query = "hello"
        component.api_key = "   "
        with patch("httpx.AsyncClient.request", new_callable=AsyncMock, return_value=_search_response([])) as request:
            await component.perform_search()
        assert "Authorization" not in request.call_args.kwargs["headers"]

        monkeypatch.setenv("ANYSEARCH_API_KEY", "env-key")
        with patch("httpx.AsyncClient.request", new_callable=AsyncMock, return_value=_search_response([])) as request:
            await component.perform_search()
        assert request.call_args.kwargs["headers"]["Authorization"] == "Bearer env-key"

        component.api_key = "explicit-key"
        with patch("httpx.AsyncClient.request", new_callable=AsyncMock, return_value=_search_response([])) as request:
            await component.perform_search()
        assert request.call_args.kwargs["headers"]["Authorization"] == "Bearer explicit-key"

    async def test_business_error_is_not_swallowed_as_empty_results(self) -> None:
        response = _json_response(
            {"code": 429, "message": "rate limit exceeded", "request_id": "req-limited"},
            status_code=200,
        )
        component = AnySearchSearchComponent()
        component.query = "hello"
        with (
            patch("httpx.AsyncClient.request", new_callable=AsyncMock, return_value=response),
            pytest.raises(anysearch_client.AnySearchAPIError) as exc_info,
        ):
            await component.perform_search()

        assert "rate limit exceeded" in str(exc_info.value)
        assert "req-limited" in str(exc_info.value)

    async def test_http_error_and_non_json_are_not_swallowed(self) -> None:
        component = AnySearchSearchComponent()
        component.query = "hello"
        error_response = _json_response(
            {"code": 1001, "error_message": "invalid query", "request_id": "req-bad"},
            status_code=400,
        )
        with (
            patch("httpx.AsyncClient.request", new_callable=AsyncMock, return_value=error_response),
            pytest.raises(anysearch_client.AnySearchAPIError, match="invalid query"),
        ):
            await component.perform_search()

        text_response = _response(502, text="bad gateway")
        with (
            patch("httpx.AsyncClient.request", new_callable=AsyncMock, return_value=text_response),
            pytest.raises(anysearch_client.AnySearchAPIError, match="non-JSON"),
        ):
            await component.perform_search()

    async def test_header_request_id_is_preserved_for_success_and_validation_errors(self) -> None:
        request = httpx.Request("POST", f"{anysearch_client.API_BASE_URL}{anysearch_client.SEARCH_PATH}")
        success = httpx.Response(
            200,
            json={"code": 0, "data": {"results": [{"title": "T", "url": "https://example.com"}]}},
            headers={"X-Request-ID": "req-header-success"},
            request=request,
        )
        with patch("httpx.AsyncClient.request", new_callable=AsyncMock, return_value=success):
            results, request_id = await anysearch_client.search("hello")
        assert results[0]["title"] == "T"
        assert request_id == "req-header-success"

        invalid = httpx.Response(
            200,
            json={"code": 0, "data": {"results": {}}},
            headers={"X-Request-ID": "req-header-invalid"},
            request=request,
        )
        with (
            patch("httpx.AsyncClient.request", new_callable=AsyncMock, return_value=invalid),
            pytest.raises(anysearch_client.AnySearchAPIError) as exc_info,
        ):
            await anysearch_client.search("hello")
        assert exc_info.value.request_id == "req-header-invalid"
        assert "req-header-invalid" in str(exc_info.value)

        body_precedence = httpx.Response(
            200,
            json={"code": 0, "request_id": "req-body", "data": {"results": []}},
            headers={"X-Request-ID": "req-header"},
            request=request,
        )
        with patch("httpx.AsyncClient.request", new_callable=AsyncMock, return_value=body_precedence):
            _results, request_id = await anysearch_client.search("hello")
        assert request_id == "req-body"

    async def test_vertical_search_uses_live_schema_and_preserves_required_keys(self) -> None:
        search_response = _search_response(
            [
                {
                    "title": "AAPL overview",
                    "url": "https://example.com/aapl",
                    "snippet": "Apple",
                    "content": "Apple content",
                }
            ],
            request_id="req-vertical",
        )
        component = AnySearchSearchComponent()
        component.query = "AAPL company fundamentals"
        component.domain = "finance"
        component.sub_domain = "finance.fundamental"
        component.params = {"market": "US", "symbol": "AAPL", "aggregation": ""}
        with patch(
            "httpx.AsyncClient.request",
            new_callable=AsyncMock,
            side_effect=[_json_response(_sub_domains_payload()), search_response],
        ) as request:
            result = await component.perform_search()

        assert len(result) == 1
        assert result.iloc[0]["url"] == "https://example.com/aapl"
        assert request.call_count == 2
        first_method, first_url = request.call_args_list[0].args
        assert first_method == "GET"
        assert first_url.endswith("/v1/sub-domains")
        assert request.call_args_list[0].kwargs["params"] == [("domain", "finance")]
        second_method, second_url = request.call_args_list[1].args
        assert second_method == "POST"
        assert second_url.endswith("/v1/search")
        assert request.call_args_list[1].kwargs["json"] == {
            "query": "AAPL company fundamentals",
            "max_results": 10,
            "tag": "finance.fundamental",
            "params": {"market": "US", "symbol": "AAPL", "type": ""},
        }

    async def test_unknown_sub_domain_is_rejected_from_live_directory(self) -> None:
        component = AnySearchSearchComponent()
        component.query = "hello"
        component.domain = "finance"
        component.sub_domain = "finance.unknown"
        with (
            patch(
                "httpx.AsyncClient.request",
                new_callable=AsyncMock,
                return_value=_json_response(_sub_domains_payload()),
            ),
            pytest.raises(ValueError, match="not found in the live directory"),
        ):
            await component.perform_search()

    async def test_update_build_config_populates_domains_and_sub_domains(self) -> None:
        domains_response = _json_response(
            {
                "code": 0,
                "request_id": "req-domains",
                "data": {"domains": [{"domain": "finance", "description": "Finance", "sub_domain_count": 1}]},
            }
        )
        component = AnySearchSearchComponent()
        build_config = {
            "domain": {"options": [], "value": ""},
            "sub_domain": {"options": [], "value": ""},
            "params": {"info": ""},
        }
        with patch(
            "httpx.AsyncClient.request",
            new_callable=AsyncMock,
            side_effect=[domains_response, _json_response(_sub_domains_payload())],
        ):
            updated = await component.update_build_config(build_config, "finance", "domain")

        assert updated["domain"]["options"] == ["finance"]
        assert updated["sub_domain"]["options"] == ["finance.fundamental"]

    async def test_clearing_domain_clears_stale_sub_domain_value(self) -> None:
        component = AnySearchSearchComponent()
        build_config = {
            "domain": {"options": ["finance"], "value": ""},
            "sub_domain": {"options": ["finance.fundamental"], "value": "finance.fundamental"},
        }
        updated = await component.update_build_config(build_config, "", "domain")
        assert updated["domain"]["options"] == ["finance"]
        assert updated["sub_domain"]["options"] == []
        assert updated["sub_domain"]["value"] == ""


@pytest.mark.unit
class TestAnySearchDirectory:
    async def test_directory_component_reads_domains_and_sub_domains(self) -> None:
        domains_response = _json_response(
            {
                "code": 0,
                "request_id": "req-domains",
                "data": {
                    "domains": [
                        {"domain": "code", "description": "Dev docs", "sub_domain_count": 1},
                        {"domain": "finance", "description": "Finance", "sub_domain_count": 1},
                    ]
                },
            }
        )
        sub_domains_response = _json_response(_sub_domains_payload())
        component = AnySearchDirectoryComponent()
        with patch(
            "httpx.AsyncClient.request",
            new_callable=AsyncMock,
            side_effect=[domains_response, sub_domains_response],
        ) as request:
            domains = await component.get_directory()
            assert list(domains["domain"]) == ["code", "finance"]

            component.mode = "Sub-domains"
            component.domain = "code, finance"
            subdomains = await component.get_directory()

        assert len(subdomains) == 1
        assert subdomains.iloc[0]["sub_domain"] == "finance.fundamental"
        schema = json.loads(subdomains.iloc[0]["params"])
        assert schema["market"]["required"] is True
        assert request.call_args_list[1].kwargs["params"] == [("domain", "code"), ("domain", "finance")]

    async def test_directory_cache_reuses_live_directory_until_cleared(self) -> None:
        response = _json_response(
            {
                "code": 0,
                "request_id": "req-cache",
                "data": {"domains": [{"domain": "code", "description": "Dev docs", "sub_domain_count": 1}]},
            }
        )
        with patch("httpx.AsyncClient.request", new_callable=AsyncMock, return_value=response) as request:
            await anysearch_client.get_domains()
            await anysearch_client.get_domains()
            assert request.call_count == 1

            anysearch_client.clear_directory_cache()
            await anysearch_client.get_domains()
            assert request.call_count == 2

    async def test_directory_cache_separates_credentials(self) -> None:
        response = _json_response(
            {
                "code": 0,
                "request_id": "req-cache",
                "data": {"domains": [{"domain": "code", "description": "Dev docs", "sub_domain_count": 1}]},
            }
        )
        with patch("httpx.AsyncClient.request", new_callable=AsyncMock, return_value=response) as request:
            await anysearch_client.get_domains(api_key="key-a")
            await anysearch_client.get_domains(api_key="key-b")
            assert request.call_count == 2

    async def test_directory_cache_evicts_expired_and_least_recently_used_entries(self, monkeypatch) -> None:
        clock = [100.0]
        calls: list[str] = []

        async def loader(key: str) -> tuple[list[dict[str, Any]], str]:
            calls.append(key)
            return [{"domain": key}], f"req-{key}"

        monkeypatch.setattr(anysearch_client.time, "monotonic", lambda: clock[0])
        monkeypatch.setattr(anysearch_client, "DIRECTORY_CACHE_TTL_SECONDS", 5.0)
        monkeypatch.setattr(anysearch_client, "MAX_DIRECTORY_CACHE_ENTRIES", 2)

        await anysearch_client._cached_directory(("a",), lambda: loader("a"))
        await anysearch_client._cached_directory(("b",), lambda: loader("b"))
        await anysearch_client._cached_directory(("a",), lambda: loader("a"))
        await anysearch_client._cached_directory(("c",), lambda: loader("c"))
        assert list(anysearch_client._directory_cache) == [("a",), ("c",)]
        await anysearch_client._cached_directory(("b",), lambda: loader("b"))
        assert list(anysearch_client._directory_cache) == [("c",), ("b",)]
        assert calls == ["a", "b", "c", "b"]

        clock[0] += 6.0
        await anysearch_client._cached_directory(("d",), lambda: loader("d"))
        assert list(anysearch_client._directory_cache) == [("d",)]

    def test_update_build_config_toggles_domain_visibility(self) -> None:
        component = AnySearchDirectoryComponent()
        build_config = {"domain": {"show": True}}
        updated = component.update_build_config(build_config, "Sub-domains", "mode")
        assert updated["domain"]["show"] is True
        updated = component.update_build_config(updated, "Domains", "mode")
        assert updated["domain"]["show"] is False


@pytest.mark.unit
class TestAnySearchExtract:
    async def test_extract_component_returns_data_and_errors(self) -> None:
        response = _json_response(
            {
                "code": 0,
                "request_id": "req-extract",
                "data": {"url": "https://example.com", "title": "Example Domain", "content": "Hello"},
            }
        )
        component = AnySearchExtractComponent()
        component.url = "https://example.com"
        with patch("httpx.AsyncClient.request", new_callable=AsyncMock, return_value=response) as request:
            result = await component.extract_content()

        assert result.data == {"title": "Example Domain", "url": "https://example.com", "content": "Hello"}
        assert component.status is not None
        assert "req-extract" in component.status
        method, url = request.call_args.args
        assert method == "POST"
        assert url == f"{anysearch_client.API_BASE_URL}/v1/extract"
        assert request.call_args.kwargs["json"] == {"url": "https://example.com"}

        error_response = _json_response(
            {"code": 400, "message": "unsupported file type", "request_id": "req-extract-error"},
            status_code=400,
        )
        with (
            patch("httpx.AsyncClient.request", new_callable=AsyncMock, return_value=error_response),
            pytest.raises(anysearch_client.AnySearchAPIError, match="unsupported file type"),
        ):
            await component.extract_content()

    async def test_request_timeout_raises_api_error(self) -> None:
        component = AnySearchExtractComponent()
        component.url = "https://example.com"
        with (
            patch(
                "httpx.AsyncClient.request",
                new_callable=AsyncMock,
                side_effect=httpx.ReadTimeout("timed out"),
            ),
            pytest.raises(anysearch_client.AnySearchAPIError, match="timed out"),
        ):
            await component.extract_content()


@pytest.mark.unit
class TestAnySearchBatchSearch:
    async def test_batch_search_keeps_successful_results_when_one_query_fails(self) -> None:
        def handler(_method, _url, **kwargs):
            query = kwargs["json"]["query"]
            if query == "bad query":
                return _json_response(
                    {"code": 429, "message": "rate limited", "request_id": "req-bad-query"},
                    status_code=429,
                )
            return _search_response(
                [{"title": f"Title for {query}", "url": "https://example.com", "snippet": "S", "content": "C"}],
                request_id=f"req-{query}",
            )

        component = AnySearchBatchSearchComponent()
        component.queries = "good query\nbad query"
        with patch("httpx.AsyncClient.request", new_callable=AsyncMock, side_effect=handler):
            result = await component.perform_batch_search()

        assert len(result) == 2
        assert result.iloc[0]["query"] == "good query"
        assert result.iloc[0]["title"] == "Title for good query"
        assert result.iloc[0]["error"] == ""
        assert result.iloc[1]["query"] == "bad query"
        assert "rate limited" in result.iloc[1]["error"]
        assert result.iloc[1]["request_id"] == "req-bad-query"
        assert "req-bad-query" in result.iloc[1]["error"]

    async def test_batch_search_rejects_more_than_five_queries(self) -> None:
        component = AnySearchBatchSearchComponent()
        component.queries = "\n".join(f"query {index}" for index in range(6))
        with (
            patch("httpx.AsyncClient.request", new_callable=AsyncMock) as request,
            pytest.raises(ValueError, match="at most 5"),
        ):
            await component.perform_batch_search()
        request.assert_not_called()
