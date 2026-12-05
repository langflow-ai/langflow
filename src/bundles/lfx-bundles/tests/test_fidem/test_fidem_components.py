"""Unit tests for the Fidem Check Shop component with mocked HTTP calls.

Requests are intercepted at ``httpx.AsyncClient.get``, so the tests exercise the
real domain cleaning, headers, polling, and error handling of the client.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from lfx.custom.custom_component.component import Component
from lfx_bundles.fidem import fidem_check_shop
from lfx_bundles.fidem.fidem_check_shop import (
    API_URL,
    FidemAPIError,
    FidemCheckShopComponent,
    clean_domain,
    fidem_lookup,
    summary,
)

# Placeholder credential for the mocked API (not a real key).
API_KEY = "test-fidem-api-key-placeholder"  # pragma: allowlist secret
DOMAIN = "tienda-demo.fidemcheck.com"

COMPLETE = {
    "domain": DOMAIN,
    "decision": "fictitious_demo",
    "identity_verified": False,
    "lookup_status": "complete",
    "company": {"code": "fictitious", "source": "fidemcheck.com"},
    "phishing_lists": {"code": "not_listed"},
}
IN_PROGRESS = {"domain": DOMAIN, "decision": "not_verified", "lookup_status": "in_progress", "retry_after_seconds": 5}


def _response(status_code: int = 200, *, json_body: Any = None, text: str | None = None) -> httpx.Response:
    request = httpx.Request("GET", API_URL)
    if text is not None:
        return httpx.Response(status_code, text=text, request=request)
    return httpx.Response(status_code, json=json_body, request=request)


def _component(**values) -> FidemCheckShopComponent:
    component = FidemCheckShopComponent()
    component.set(**{"domain": DOMAIN, **values})
    return component


@pytest.mark.unit
def test_input_names_do_not_shadow_component_attributes() -> None:
    shadowed = [inp.name for inp in FidemCheckShopComponent.inputs if hasattr(Component, inp.name)]
    assert not shadowed, f"FidemCheckShopComponent inputs shadow Component attributes: {shadowed}"


@pytest.mark.unit
def test_metadata() -> None:
    component = FidemCheckShopComponent()
    assert component.icon == "Fidem"
    assert "fidemcheck.com" in component.documentation
    api_key = next(inp for inp in FidemCheckShopComponent.inputs if inp.name == "api_key")
    assert api_key.required is False
    domain = next(inp for inp in FidemCheckShopComponent.inputs if inp.name == "domain")
    assert domain.tool_mode is True


@pytest.mark.unit
class TestCleanDomain:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("tienda-demo.fidemcheck.com", DOMAIN),
            ("  TIENDA-DEMO.FidemCheck.com. ", DOMAIN),
            ("https://tienda-demo.fidemcheck.com/product/1?ref=a#top", DOMAIN),
            ("http://www.tienda-demo.fidemcheck.com:443/", DOMAIN),
        ],
    )
    def test_accepts_domains_and_urls(self, value: str, expected: str) -> None:
        assert clean_domain(value) == expected

    @pytest.mark.parametrize(
        ("value", "message"),
        [
            ("", "Give the shop's domain"),
            ("localhost", "not a shop domain"),
            ("https://user:pass@tienda-demo.fidemcheck.com/", "without a user name"),
            ("http://127.0.0.1/", "not an IP address"),
            ("shop.internal", "public shop domain"),
            ("bad_domain.com", "not a shop domain"),
            ("a" * 3000, "too long"),
        ],
    )
    def test_refuses_non_public_domains(self, value: str, message: str) -> None:
        with pytest.raises(FidemAPIError, match=message):
            clean_domain(value)


@pytest.mark.unit
class TestLookup:
    async def test_keyless_lookup_sends_only_the_domain(self) -> None:
        get = AsyncMock(return_value=_response(json_body=COMPLETE))
        with patch("httpx.AsyncClient.get", get):
            answer = await fidem_lookup(DOMAIN)

        assert answer == COMPLETE
        assert get.call_args.args == (API_URL,)
        assert get.call_args.kwargs["params"] == {"domain": DOMAIN}
        assert "Authorization" not in get.call_args.kwargs["headers"]

    async def test_api_key_is_sent_as_bearer(self) -> None:
        get = AsyncMock(return_value=_response(json_body=COMPLETE))
        with patch("httpx.AsyncClient.get", get):
            await fidem_lookup(DOMAIN, api_key=API_KEY)

        assert get.call_args.kwargs["headers"]["Authorization"] == f"Bearer {API_KEY}"

    async def test_waits_for_an_unfinished_lookup(self) -> None:
        get = AsyncMock(side_effect=[_response(json_body=IN_PROGRESS), _response(json_body=COMPLETE)])
        sleep = AsyncMock()
        with patch("httpx.AsyncClient.get", get), patch.object(fidem_check_shop.asyncio, "sleep", sleep):
            answer = await fidem_lookup(DOMAIN, max_wait=45)

        assert answer == COMPLETE
        assert get.await_count == 2
        sleep.assert_awaited_once_with(5.0)

    async def test_retry_wait_is_capped(self) -> None:
        slow = {**IN_PROGRESS, "lookup_status": "busy", "retry_after_seconds": 600}
        get = AsyncMock(side_effect=[_response(json_body=slow), _response(json_body=COMPLETE)])
        sleep = AsyncMock()
        with patch("httpx.AsyncClient.get", get), patch.object(fidem_check_shop.asyncio, "sleep", sleep):
            await fidem_lookup(DOMAIN, max_wait=120)

        sleep.assert_awaited_once_with(60.0)

    async def test_returns_the_partial_answer_when_the_wait_would_pass_max_wait(self) -> None:
        get = AsyncMock(return_value=_response(json_body=IN_PROGRESS))
        sleep = AsyncMock()
        with patch("httpx.AsyncClient.get", get), patch.object(fidem_check_shop.asyncio, "sleep", sleep):
            answer = await fidem_lookup(DOMAIN, max_wait=1)

        assert answer["lookup_status"] == "in_progress"
        assert get.await_count == 1
        sleep.assert_not_awaited()

    async def test_next_request_must_fit_in_max_wait(self) -> None:
        # 15 s of wait fits in 30 s, but 15 s plus a 20 s request does not.
        partial = {**IN_PROGRESS, "retry_after_seconds": 15}
        get = AsyncMock(return_value=_response(json_body=partial))
        sleep = AsyncMock()
        with patch("httpx.AsyncClient.get", get), patch.object(fidem_check_shop.asyncio, "sleep", sleep):
            answer = await fidem_lookup(DOMAIN, max_wait=30, timeout=20)

        assert answer["lookup_status"] == "in_progress"
        assert get.await_count == 1
        sleep.assert_not_awaited()

    @pytest.mark.parametrize(
        ("status", "body", "message"),
        [
            (401, {"error": "invalid_api_key"}, "did not accept the API key"),
            (429, {"error": "monthly_quota_exceeded"}, "used its lookups for the month"),
            (429, {"error": "rate_limited"}, "Too many Fidem lookups"),
            (400, {"error": "invalid_domain", "detail": "not a domain"}, "could not check .*: not a domain"),
            (503, {"detail": "Service unavailable"}, "could not check .*: Service unavailable"),
            (500, {}, "could not check .*: status 500"),
        ],
    )
    async def test_error_answers(self, status: int, body: dict, message: str) -> None:
        with (
            patch("httpx.AsyncClient.get", AsyncMock(return_value=_response(status, json_body=body))),
            pytest.raises(FidemAPIError, match=message),
        ):
            await fidem_lookup(DOMAIN, api_key=API_KEY)

    async def test_error_detail_never_echoes_the_key(self) -> None:
        body = {"error": "bad_request", "detail": f"key {API_KEY} refused"}
        with (
            patch("httpx.AsyncClient.get", AsyncMock(return_value=_response(400, json_body=body))),
            pytest.raises(FidemAPIError) as excinfo,
        ):
            await fidem_lookup(DOMAIN, api_key=API_KEY)

        assert API_KEY not in str(excinfo.value)
        assert "***" in str(excinfo.value)

    async def test_body_that_is_not_json(self) -> None:
        with (
            patch("httpx.AsyncClient.get", AsyncMock(return_value=_response(502, text="Bad gateway"))),
            pytest.raises(FidemAPIError, match="status 502 and no readable data"),
        ):
            await fidem_lookup(DOMAIN)

    async def test_transport_error(self) -> None:
        error = httpx.ConnectError("connection refused", request=httpx.Request("GET", API_URL))
        with (
            patch("httpx.AsyncClient.get", AsyncMock(side_effect=error)),
            pytest.raises(FidemAPIError, match=r"Could not reach fidemcheck\.com"),
        ):
            await fidem_lookup(DOMAIN)


@pytest.mark.unit
class TestSummary:
    def test_verified(self) -> None:
        line = summary({"domain": "shop.com", "decision": "verified", "identity_verified": True})
        assert line == (
            "shop.com: identity verified and signed by Fidem. "
            "This clears the identity check only: check the payee and the amount before paying."
        )

    def test_not_verified_is_not_fraud(self) -> None:
        line = summary({"domain": "shop.com", "decision": "not_verified"})
        assert "identity not verified (not_verified)" in line
        assert "not a sign of fraud" in line

    def test_fictitious_demo(self) -> None:
        assert "Never pay it" in summary(COMPLETE)

    def test_phishing_and_partial_notes(self) -> None:
        line = summary({**IN_PROGRESS, "phishing_lists": {"code": "listed"}})
        assert "do not pay" in line
        assert "had not finished" in line


@pytest.mark.unit
class TestCheckShopComponent:
    async def test_returns_summary_and_full_answer(self) -> None:
        with patch("httpx.AsyncClient.get", AsyncMock(return_value=_response(json_body=COMPLETE))):
            data = await _component(domain="https://tienda-demo.fidemcheck.com/cart").check_shop()

        # Data keeps its text under the "text" key; everything else is Fidem's answer.
        assert {key: value for key, value in data.data.items() if key != "text"} == COMPLETE
        first_line, rest = data.text.split("\n", 1)
        assert first_line == summary(COMPLETE)
        assert json.loads(rest) == COMPLETE

    async def test_error_is_returned_as_data(self) -> None:
        get = AsyncMock()
        with patch("httpx.AsyncClient.get", get):
            data = await _component(domain="localhost").check_shop()

        get.assert_not_awaited()
        assert "not a shop domain" in data.data["error"]
        assert data.text == data.data["error"]

    async def test_error_log_does_not_echo_the_input(self) -> None:
        log = AsyncMock()
        with patch.object(fidem_check_shop.logger, "aerror", log):
            data = await _component(domain="Jane Doe").check_shop()

        assert "error" in data.data
        logged = " ".join(str(arg) for call in log.await_args_list for arg in call.args)
        assert "jane" not in logged.lower()
