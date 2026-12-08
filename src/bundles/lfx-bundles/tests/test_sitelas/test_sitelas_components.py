"""Unit tests for the Sitelas components with mocked HTTP calls.

Requests are intercepted at ``httpx.AsyncClient.request``, so the tests exercise the
real paths, headers, bodies, query parameters, polling and error handling.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import httpx
import pytest
from lfx.custom.custom_component.component import Component
from lfx_bundles.sitelas import sitelas_common
from lfx_bundles.sitelas.sitelas_ask_assistant import SitelasAskAssistantComponent
from lfx_bundles.sitelas.sitelas_common import DEFAULT_BASE_URL
from lfx_bundles.sitelas.sitelas_create_site import SitelasCreateSiteComponent
from lfx_bundles.sitelas.sitelas_get_request import SitelasGetRequestComponent
from lfx_bundles.sitelas.sitelas_list_sites import SitelasListSitesComponent
from lfx_bundles.sitelas.sitelas_list_submissions import SitelasListSubmissionsComponent
from lfx_bundles.sitelas.sitelas_list_templates import SitelasListTemplatesComponent

# Placeholder credential for the mocked API (not a real key).
API_KEY = "stl_pat_test_placeholder"  # pragma: allowlist secret
API = f"{DEFAULT_BASE_URL}/api/v1"

ALL_COMPONENTS = [
    SitelasListSitesComponent,
    SitelasListTemplatesComponent,
    SitelasCreateSiteComponent,
    SitelasAskAssistantComponent,
    SitelasGetRequestComponent,
    SitelasListSubmissionsComponent,
]

SITES = [
    {"id": "s1", "subdomain": "joes-roofing", "published": True, "live_url": "https://joes-roofing.sitelas.com"},
    {"id": "s2", "subdomain": "bakery-austin", "published": False, "preview_url": "https://preview-bakery"},
]
TEMPLATES = [
    {"slug": "soffit", "name": "Soffit", "category": "business", "description": "Home services."},
    {"slug": "crumb", "name": "Crumb", "category": "food", "description": "A bakery."},
]
WORKING = {"id": "task_1", "status": "working", "reply": None}
DONE = {
    "id": "task_1",
    "status": "completed",
    "reply": "Changed the headline.",
    "preview_url": "https://preview-joes-roofing.sitelas.com",
    "awaiting_approval": True,
    "approve_url": "https://sitelas.com/approve/task_1",
}


def _response(status_code: int = 200, *, json_body: Any = None, text: str | None = None) -> httpx.Response:
    request = httpx.Request("GET", API)
    if text is not None:
        return httpx.Response(status_code, text=text, request=request)
    return httpx.Response(status_code, json=json_body, request=request)


def _error(status_code: int, code: str, message: str) -> httpx.Response:
    return _response(status_code, json_body={"error": {"code": code, "message": message}})


def _component(component_class: type[Component], **values: Any) -> Component:
    component = component_class()
    component.set(api_key=API_KEY, **values)
    return component


@pytest.fixture(autouse=True)
def _default_base_url(monkeypatch):
    monkeypatch.delenv("SITELAS_BASE_URL", raising=False)


@pytest.fixture
def fast_polling(monkeypatch):
    monkeypatch.setattr(sitelas_common, "POLL_SECONDS", 0.0)


@pytest.mark.unit
@pytest.mark.parametrize("component_class", ALL_COMPONENTS)
def test_component_contract(component_class: type[Component]) -> None:
    """Inputs do not shadow ``Component`` attributes, and every component can be an Agent tool."""
    shadowed = [inp.name for inp in component_class.inputs if hasattr(Component, inp.name)]
    assert not shadowed, f"{component_class.__name__} inputs shadow Component attributes: {shadowed}"
    assert any(getattr(inp, "tool_mode", False) for inp in component_class.inputs)
    assert component_class.icon == "Sitelas"
    assert component_class.documentation.startswith("https://sitelas.com/docs")
    assert component_class.inputs[0].name == "api_key"
    assert all(output.info for output in component_class.outputs)


@pytest.mark.unit
async def test_tool_names_and_descriptions() -> None:
    tools = []
    for component_class in ALL_COMPONENTS:
        tools.extend(await _component(component_class).to_toolkit())
    names = {tool.name for tool in tools}
    assert names == {
        "sitelas_list_sites",
        "sitelas_list_templates",
        "sitelas_create_site",
        "sitelas_ask_assistant",
        "sitelas_get_request",
        "sitelas_list_submissions",
    }
    ask = next(tool for tool in tools if tool.name == "sitelas_ask_assistant")
    assert "never publishes" in ask.description
    assert set(ask.args_schema.model_json_schema()["properties"]) == {
        "site_id",
        "instruction",
        "image_urls",
        "request_id",
    }
    assert "status 'unknown'" in ask.description


@pytest.mark.unit
class TestRequests:
    async def test_list_sites_sends_bearer_key(self) -> None:
        with patch("httpx.AsyncClient.request", return_value=_response(json_body=SITES)) as mock_request:
            result = await _component(SitelasListSitesComponent).sitelas_list_sites()

        method, url = mock_request.call_args.args
        assert (method, url) == ("GET", f"{API}/sites")
        assert mock_request.call_args.kwargs["headers"]["Authorization"] == f"Bearer {API_KEY}"
        assert list(result["id"]) == ["s1", "s2"]

    async def test_list_sites_search_filters_by_subdomain(self) -> None:
        with patch("httpx.AsyncClient.request", return_value=_response(json_body=SITES)):
            result = await _component(SitelasListSitesComponent, search="BAKERY").sitelas_list_sites()

        assert list(result["id"]) == ["s2"]

    async def test_base_url_can_be_overridden(self, monkeypatch) -> None:
        monkeypatch.setenv("SITELAS_BASE_URL", "http://localhost:3007/")
        with patch("httpx.AsyncClient.request", return_value=_response(json_body=[])) as mock_request:
            await _component(SitelasListSitesComponent).sitelas_list_sites()

        assert mock_request.call_args.args[1] == "http://localhost:3007/api/v1/sites"

    async def test_list_templates_filters_by_category(self) -> None:
        with patch("httpx.AsyncClient.request", return_value=_response(json_body=TEMPLATES)) as mock_request:
            result = await _component(SitelasListTemplatesComponent, category="Food").sitelas_list_templates()

        assert mock_request.call_args.args == ("GET", f"{API}/templates")
        assert list(result["slug"]) == ["crumb"]

    async def test_create_site_posts_template_and_name(self) -> None:
        site = {"id": "s3", "subdomain": "crumb-co", "published": False, "preview_url": "https://preview-crumb-co"}
        with patch("httpx.AsyncClient.request", return_value=_response(201, json_body=site)) as mock_request:
            result = await _component(
                SitelasCreateSiteComponent, template_slug=" crumb ", site_name="Crumb & Co", subdomain=""
            ).sitelas_create_site()

        assert mock_request.call_args.args == ("POST", f"{API}/sites")
        assert mock_request.call_args.kwargs["json"] == {"template": "crumb", "name": "Crumb & Co"}
        assert {key: result.data[key] for key in site} == site
        assert result.text == "https://preview-crumb-co"

    async def test_create_site_sends_subdomain_when_given(self) -> None:
        with patch("httpx.AsyncClient.request", return_value=_response(201, json_body={"id": "s3"})) as mock_request:
            await _component(
                SitelasCreateSiteComponent, template_slug="crumb", site_name="Crumb", subdomain="crumb-co"
            ).sitelas_create_site()

        assert mock_request.call_args.kwargs["json"]["subdomain"] == "crumb-co"

    async def test_create_site_refusal_is_readable(self) -> None:
        refusal = _error(403, "account_too_new", "Accounts can create sites through the API after 3 days.")
        with patch("httpx.AsyncClient.request", return_value=refusal):
            result = await _component(
                SitelasCreateSiteComponent, template_slug="crumb", site_name="Crumb"
            ).sitelas_create_site()

        assert result.data["error"]["code"] == "account_too_new"
        assert result.data["error"]["message"] == "Accounts can create sites through the API after 3 days."
        assert "after 3 days" in result.text
        assert "HTTP 403" in result.text

    async def test_create_site_requires_template_and_name(self) -> None:
        with patch("httpx.AsyncClient.request") as mock_request:
            result = await _component(SitelasCreateSiteComponent, template_slug="crumb").sitelas_create_site()

        mock_request.assert_not_called()
        assert result.data["error"]["code"] == "invalid_input"

    async def test_get_request_escapes_the_id(self) -> None:
        with patch("httpx.AsyncClient.request", return_value=_response(json_body=DONE)) as mock_request:
            result = await _component(SitelasGetRequestComponent, request_id="task/1").sitelas_get_request()

        assert mock_request.call_args.args == ("GET", f"{API}/assistant/tasks/task%2F1")
        assert result.text == "Changed the headline."
        assert result.data["approve_url"] == DONE["approve_url"]

    async def test_list_submissions_clamps_limit_and_filters(self) -> None:
        rows = [{"id": "sub1", "form_type": "quote", "fields": {"name": "Ann"}}]
        with patch("httpx.AsyncClient.request", return_value=_response(json_body=rows)) as mock_request:
            result = await _component(
                SitelasListSubmissionsComponent, site_id="s1", limit=500, form_type="quote"
            ).sitelas_list_submissions()

        assert mock_request.call_args.args == ("GET", f"{API}/sites/s1/submissions")
        assert mock_request.call_args.kwargs["params"] == {"limit": 100, "form_type": "quote"}
        assert list(result["id"]) == ["sub1"]

    async def test_list_submissions_leaves_out_empty_form_type(self) -> None:
        with patch("httpx.AsyncClient.request", return_value=_response(json_body=[])) as mock_request:
            await _component(SitelasListSubmissionsComponent, site_id="s1").sitelas_list_submissions()

        assert mock_request.call_args.kwargs["params"] == {"limit": 20}

    async def test_list_error_is_a_readable_row(self) -> None:
        with patch("httpx.AsyncClient.request", return_value=_error(401, "invalid_api_key", "That key is not valid.")):
            result = await _component(SitelasListSitesComponent).sitelas_list_sites()

        assert len(result) == 1
        assert "That key is not valid." in result["text"][0]
        assert result["error"][0]["code"] == "invalid_api_key"

    async def test_network_error_is_readable(self) -> None:
        with patch("httpx.AsyncClient.request", side_effect=httpx.ConnectError("boom")):
            result = await _component(SitelasGetRequestComponent, request_id="task_1").sitelas_get_request()

        assert result.data["error"]["code"] == "network_error"
        assert "Could not reach Sitelas" in result.text

    async def test_non_json_answer_is_readable(self) -> None:
        with patch("httpx.AsyncClient.request", return_value=_response(text="<html>oops</html>")):
            result = await _component(SitelasGetRequestComponent, request_id="task_1").sitelas_get_request()

        assert result.data["error"]["code"] == "invalid_response"

    async def test_missing_api_key_makes_no_request(self) -> None:
        component = SitelasListSitesComponent()
        component.set(api_key="")
        with patch("httpx.AsyncClient.request") as mock_request:
            result = await component.sitelas_list_sites()

        mock_request.assert_not_called()
        assert result["error"][0]["code"] == "missing_api_key"


@pytest.mark.unit
@pytest.mark.usefixtures("fast_polling")
class TestAskAssistant:
    def _ask(self, **values: Any) -> SitelasAskAssistantComponent:
        values = {"site_id": "s1", "instruction": "Change the hero headline to 'Roofing done right'", **values}
        return _component(SitelasAskAssistantComponent, **values)

    async def test_starts_without_waiting_then_polls_until_done(self) -> None:
        responses = [_response(202, json_body=WORKING), _response(json_body=WORKING), _response(json_body=DONE)]
        with patch("httpx.AsyncClient.request", side_effect=responses) as mock_request:
            result = await self._ask(
                image_urls="https://a.example/1.jpg,\nhttps://a.example/2.jpg"
            ).sitelas_ask_assistant()

        start = mock_request.call_args_list[0]
        assert start.args == ("POST", f"{API}/sites/s1/assistant")
        body = start.kwargs["json"]
        assert body["wait"] is False
        assert len(body["request_id"]) == 32
        assert body["image_urls"] == ["https://a.example/1.jpg", "https://a.example/2.jpg"]
        assert [call.args for call in mock_request.call_args_list[1:]] == [("GET", f"{API}/assistant/tasks/task_1")] * 2
        assert result.data["status"] == "completed"
        assert result.text == "Changed the headline."

    async def test_returns_working_with_id_after_the_deadline(self) -> None:
        with patch("httpx.AsyncClient.request", return_value=_response(202, json_body=WORKING)) as mock_request:
            result = await self._ask(max_wait=0).sitelas_ask_assistant()

        assert mock_request.call_count == 1
        assert result.data["status"] == "working"
        assert result.data["id"] == "task_1"
        assert "Do not send it again" in result.data["note"]

    async def test_retries_the_start_once_with_the_same_request_id(self) -> None:
        responses = [_error(503, "unavailable", "Try again."), _response(202, json_body=DONE)]
        with patch("httpx.AsyncClient.request", side_effect=responses) as mock_request:
            result = await self._ask().sitelas_ask_assistant()

        first, second = (call.kwargs["json"]["request_id"] for call in mock_request.call_args_list)
        assert first == second
        assert result.data["status"] == "completed"

    @pytest.mark.parametrize(
        "failures",
        [
            [httpx.ReadTimeout("slow"), httpx.ReadTimeout("slow")],
            [_error(503, "unavailable", "Try again."), _error(503, "unavailable", "Try again.")],
            [httpx.ConnectError("dropped"), _error(504, "gateway_timeout", "No answer.")],
        ],
    )
    async def test_unanswered_start_and_retry_return_unknown_with_the_request_id(self, failures) -> None:
        with patch("httpx.AsyncClient.request", side_effect=failures) as mock_request:
            result = await self._ask().sitelas_ask_assistant()

        assert mock_request.call_count == 2
        first, second = (call.kwargs["json"]["request_id"] for call in mock_request.call_args_list)
        assert first == second
        assert "error" not in result.data
        assert result.data["status"] == "unknown"
        assert result.data["request_id"] == first
        assert result.data["site_id"] == "s1"
        assert f"request_id '{first}'" in result.data["note"]
        assert "sitelas_ask_assistant" in result.data["note"]
        assert result.text == result.data["note"]

    async def test_a_refusal_on_the_retry_is_an_error(self) -> None:
        responses = [httpx.ReadTimeout("slow"), _error(409, "request_id_reused", "That id was used.")]
        with patch("httpx.AsyncClient.request", side_effect=responses) as mock_request:
            result = await self._ask().sitelas_ask_assistant()

        assert mock_request.call_count == 2
        assert result.data["error"]["code"] == "request_id_reused"

    async def test_a_given_request_id_is_sent_as_is(self) -> None:
        with patch("httpx.AsyncClient.request", return_value=_response(202, json_body=DONE)) as mock_request:
            result = await self._ask(request_id=" req:abc-1.2_3 ").sitelas_ask_assistant()

        assert mock_request.call_args.kwargs["json"]["request_id"] == "req:abc-1.2_3"
        assert result.data["status"] == "completed"

    async def test_rejects_a_malformed_request_id(self) -> None:
        with patch("httpx.AsyncClient.request") as mock_request:
            result = await self._ask(request_id="has spaces").sitelas_ask_assistant()

        mock_request.assert_not_called()
        assert result.data["error"]["code"] == "invalid_input"

    async def test_does_not_retry_a_refusal(self) -> None:
        with patch("httpx.AsyncClient.request", return_value=_error(402, "no_credits", "Out of AI credits.")) as mock:
            result = await self._ask().sitelas_ask_assistant()

        assert mock.call_count == 1
        assert result.data["error"]["code"] == "no_credits"

    async def test_failed_status_check_says_it_is_still_running(self) -> None:
        responses = [_response(202, json_body=WORKING), httpx.ConnectError("dropped")]
        with patch("httpx.AsyncClient.request", side_effect=responses):
            result = await self._ask().sitelas_ask_assistant()

        assert result.data["status"] == "working"
        assert result.data["id"] == "task_1"
        assert "still running" in result.data["note"]
        assert "Do not send it again" in result.text

    async def test_rejects_an_empty_or_too_long_instruction(self) -> None:
        with patch("httpx.AsyncClient.request") as mock_request:
            empty = await self._ask(instruction="  ").sitelas_ask_assistant()
            too_long = await self._ask(instruction="x" * 4001).sitelas_ask_assistant()

        mock_request.assert_not_called()
        assert empty.data["error"]["code"] == "invalid_input"
        assert "4000" in too_long.text
