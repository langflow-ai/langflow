"""Unit tests for the Pipeworx components with mocked HTTP calls.

Requests are intercepted at ``httpx.Client.request``, so the tests exercise the
real endpoint, headers, payloads and error handling of the client.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import httpx
import pytest
from lfx.custom.custom_component.component import Component
from lfx_bundles.pipeworx.pipeworx_ask import PipeworxAskComponent
from lfx_bundles.pipeworx.pipeworx_common import API_BASE_URL, USER_AGENT
from lfx_bundles.pipeworx.pipeworx_discover_tools import PipeworxDiscoverToolsComponent

# Placeholder credential for the mocked API (not a real key).
API_KEY = "test-pipeworx-api-key-placeholder"  # pragma: allowlist secret

ASK_BODY = {
    "question": "population of Norway",
    "answer": [
        {"ask_pipeworx": {"tool_selected": "get_population", "pack": "worldbank"}},
        {"country": "NO", "population": 5550203},
    ],
    "tier": "anonymous",
}
TOOLS_BODY = {
    "query": "weather",
    "count": 2,
    "tools": [
        {
            "name": "weather_get_forecast",
            "pack": "weather",
            "description": "Forecast.",
            "inputSchema": {"type": "object"},
        },
        {"name": "weather_now", "pack": "weather", "description": "Current conditions."},
    ],
}


def _response(status_code: int = 200, *, json_body: Any = None, text: str | None = None) -> httpx.Response:
    request = httpx.Request("GET", API_BASE_URL)
    if text is not None:
        return httpx.Response(status_code, text=text, request=request)
    return httpx.Response(status_code, json=json_body, request=request)


def _ask(**values) -> PipeworxAskComponent:
    component = PipeworxAskComponent()
    component.set(**{"question": "population of Norway", **values})
    return component


def _discover(**values) -> PipeworxDiscoverToolsComponent:
    component = PipeworxDiscoverToolsComponent()
    component.set(**{"query": "weather", **values})
    return component


@pytest.mark.unit
@pytest.mark.parametrize("component_class", [PipeworxAskComponent, PipeworxDiscoverToolsComponent])
def test_input_names_do_not_shadow_component_attributes(component_class: type[Component]) -> None:
    shadowed = [inp.name for inp in component_class.inputs if hasattr(Component, inp.name)]
    assert not shadowed, f"{component_class.__name__} inputs shadow Component attributes: {shadowed}"


@pytest.mark.unit
@pytest.mark.parametrize("component_class", [PipeworxAskComponent, PipeworxDiscoverToolsComponent])
def test_metadata(component_class: type[Component]) -> None:
    component = component_class()
    assert component.icon == "Plug"
    assert "pipeworx.io" in component.documentation
    api_key = next(inp for inp in component_class.inputs if inp.name == "api_key")
    assert api_key.required is False


@pytest.mark.unit
class TestPipeworxAsk:
    def test_anonymous_ask_posts_question_without_key(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body=ASK_BODY)) as request:
            result = _ask().ask()

        method, url = request.call_args.args
        assert (method, url) == ("POST", f"{API_BASE_URL}/ask")
        assert request.call_args.kwargs["json"] == {"question": "population of Norway"}
        headers = request.call_args.kwargs["headers"]
        assert headers["User-Agent"] == USER_AGENT
        assert "X-API-Key" not in headers
        assert result.data["answer"] == ASK_BODY["answer"]
        assert result.data["tier"] == "anonymous"

    def test_text_drops_the_routing_metadata_block(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body=ASK_BODY)):
            result = _ask().ask()

        assert "ask_pipeworx" not in result.text
        assert "5550203" in result.text

    def test_api_key_is_sent_as_header(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body=ASK_BODY)) as request:
            _ask(api_key=f"  {API_KEY}  ").ask()

        assert request.call_args.kwargs["headers"]["X-API-Key"] == API_KEY

    def test_empty_question_makes_no_request(self) -> None:
        with patch("httpx.Client.request") as request:
            result = _ask(question="   ").ask()

        request.assert_not_called()
        assert result.data["error"] == "Enter a question."

    def test_rate_limit_error_is_returned_and_key_is_redacted(self) -> None:
        body = {"error": {"message": f"Too many requests for {API_KEY}"}}
        with patch("httpx.Client.request", return_value=_response(429, json_body=body)):
            result = _ask(api_key=API_KEY).ask()

        error = result.data["error"]
        assert "rate limit exceeded (429)" in error
        assert API_KEY not in error

    def test_key_cut_at_the_detail_limit_is_still_redacted(self) -> None:
        body = {"message": "x" * 290 + API_KEY}
        with patch("httpx.Client.request", return_value=_response(500, json_body=body)):
            result = _ask(api_key=API_KEY).ask()

        assert API_KEY[:10] not in result.data["error"]

    def test_non_json_response_is_an_error(self) -> None:
        with patch("httpx.Client.request", return_value=_response(text="<html>bad gateway</html>")):
            result = _ask().ask()

        assert "not JSON" in result.data["error"]

    def test_timeout_is_an_error(self) -> None:
        with patch("httpx.Client.request", side_effect=httpx.ReadTimeout("slow")):
            result = _ask(timeout=2.5).ask()

        assert result.data["error"] == "Pipeworx request timed out after 2.5 seconds."


@pytest.mark.unit
class TestPipeworxDiscoverTools:
    def test_discover_sends_query_and_limit(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body=TOOLS_BODY)) as request:
            data = _discover(limit=5).discover()

        method, url = request.call_args.args
        assert (method, url) == ("GET", f"{API_BASE_URL}/tools")
        assert request.call_args.kwargs["params"] == {"q": "weather", "limit": 5}
        assert [item.data["name"] for item in data] == ["weather_get_forecast", "weather_now"]
        assert data[1].text == "Current conditions."

    def test_limit_is_clamped(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body=TOOLS_BODY)) as request:
            _discover(limit=500).discover()

        assert request.call_args.kwargs["params"]["limit"] == 50

    def test_api_key_is_sent_as_header(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body=TOOLS_BODY)) as request:
            _discover(api_key=API_KEY).discover()

        assert request.call_args.kwargs["headers"]["X-API-Key"] == API_KEY

    def test_empty_query_makes_no_request(self) -> None:
        with patch("httpx.Client.request") as request:
            data = _discover(query=" ").discover()

        request.assert_not_called()
        assert data[0].data["error"] == "Enter a search query."

    def test_response_without_tools_list_is_an_error(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body={"count": 0})):
            data = _discover().discover()

        assert "without a tools list" in data[0].data["error"]

    def test_dataframe_output_has_one_row_per_tool(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body=TOOLS_BODY)):
            frame = _discover().discover_dataframe()

        assert len(frame) == 2
        assert list(frame["name"]) == ["weather_get_forecast", "weather_now"]
