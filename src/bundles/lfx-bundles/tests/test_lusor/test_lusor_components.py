"""Unit tests for the Lusor bundle client and components with mocked HTTP calls."""

from __future__ import annotations

import contextlib
import json
import pickle
import socket
import ssl
import threading
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpcore
import httpx
import pytest
from lfx.custom.custom_component.component import Component
from lfx_bundles.lusor import (
    LusorAgentComponent,
    LusorInteractComponent,
    LusorScrapeComponent,
    LusorSearchComponent,
)
from lfx_bundles.lusor.lusor_common import (
    _POLL_DEADLINE_VAR,
    DEFAULT_BASE_URL,
    LusorClientError,
    LusorRestClient,
    LusorTimeoutError,
    _DeadlineNetworkStream,
    _PollDeadlineState,
    validate_base_url,
    validate_direct_actions,
    validate_task_id,
)

# Placeholder credential for mocked API tests (not a real key).
API_KEY = "test-lusor-api-key-placeholder"  # pragma: allowlist secret

ALL_COMPONENTS = [
    LusorScrapeComponent,
    LusorSearchComponent,
    LusorInteractComponent,
    LusorAgentComponent,
]


def _make(component_class: type[Component], **values: Any) -> Any:
    component = component_class()
    component.set(**{"api_key": API_KEY, **values})
    return component


def _make_transport(handler: Any) -> tuple[httpx.MockTransport, list[httpx.Request]]:
    requests: list[httpx.Request] = []

    def _wrapped(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    return httpx.MockTransport(_wrapped), requests


def _mock_client_factory(handler: Any) -> tuple[Any, list[httpx.Request]]:
    transport, requests = _make_transport(handler)
    real_cls = LusorRestClient

    def _factory(*args: Any, **kwargs: Any) -> LusorRestClient:
        kwargs["transport"] = transport
        kwargs["sleep_fn"] = lambda _: None
        return real_cls(*args, **kwargs)

    return _factory, requests


@pytest.mark.unit
@pytest.mark.parametrize("component_class", ALL_COMPONENTS)
def test_input_names_do_not_shadow_component_attributes(component_class: type[Component]) -> None:
    shadowed = [inp.name for inp in component_class.inputs if hasattr(Component, inp.name)]
    assert not shadowed, f"{component_class.__name__} inputs shadow Component attributes: {shadowed}"


@pytest.mark.unit
@pytest.mark.parametrize("component_class", ALL_COMPONENTS)
def test_component_metadata(component_class: type[Component]) -> None:
    component = component_class()
    assert component.icon == "Lusor"
    assert component.documentation.startswith("https://docs.lusor.ai")
    api_inputs = [inp for inp in component_class.inputs if inp.name == "api_key"]
    assert len(api_inputs) == 1
    assert api_inputs[0].required is True
    assert api_inputs[0].__class__.__name__ == "SecretStrInput"
    assert any(getattr(inp, "tool_mode", False) for inp in component_class.inputs)


@pytest.mark.unit
def test_validate_base_url_enforces_https_and_strict_loopback() -> None:
    assert validate_base_url(None) == DEFAULT_BASE_URL
    assert validate_base_url("") == DEFAULT_BASE_URL
    assert validate_base_url("https://api.lusor.ai/") == DEFAULT_BASE_URL
    assert validate_base_url("http://localhost:8787/") == "http://localhost:8787"
    assert validate_base_url("http://127.0.0.1:8787") == "http://127.0.0.1:8787"
    assert validate_base_url("http://[::1]:8787") == "http://[::1]:8787"

    invalid_urls = [
        "http://api.lusor.ai",
        "http://127.0.0.2:8787",
        "ftp://api.lusor.ai",
        "https://user:pass@api.lusor.ai",
        "https://@api.lusor.ai",
        "https://api.lusor.ai/@v1",
        "https://api.lusor.ai/user@host",
        "http://localhost:8787/@test",
        "https://api.lusor.ai?foo=bar",
        "https://api.lusor.ai#frag",
        "https://api.lusor.ai?",
        "https://api.lusor.ai#",
        "https://api.lusor.ai/?",
        "https://api.lusor.ai/#",
        "https://api.lusor.ai/a\nb",
        "https://api.lusor.ai/a b",
    ]
    for bad in invalid_urls:
        with pytest.raises(ValueError, match=r"Lusor API base URL|Plain HTTP"):
            validate_base_url(bad)


@pytest.mark.unit
def test_validate_task_id_rejects_traversal_and_unsafe_chars() -> None:
    assert validate_task_id("int_123-abc.1:2") == "int_123-abc.1:2"
    for bad in ("", " ", ".", "..", "../evil", "id/path", "id?x=1", "id with space"):
        with pytest.raises(ValueError, match="task_id"):
            validate_task_id(bad)


@pytest.mark.unit
def test_client_blocks_redirects_and_redacts_secrets() -> None:
    test_key = "test-lusor-redaction-placeholder"  # pragma: allowlist secret

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/scrape":
            return httpx.Response(302, headers={"Location": "https://evil.example/leak"})
        padding = "x" * 290
        return httpx.Response(
            401,
            json={"error": f"unauthorized:{test_key}", "message": f"{padding}{test_key}"},
        )

    transport, requests = _make_transport(handler)
    with LusorRestClient(api_key=test_key, transport=transport) as client:
        assert test_key not in repr(client)
        assert test_key not in str(client)
        with pytest.raises(TypeError, match="cannot be pickled"):
            pickle.dumps(client)

        with pytest.raises(LusorClientError) as redirect_exc:
            client.scrape({"url": "app://settings"}, wait=False)
        assert redirect_exc.value.error_code == "redirect_blocked"
        assert redirect_exc.value.status_code == 302
        assert test_key not in str(redirect_exc.value)

        with pytest.raises(LusorClientError) as auth_exc:
            client.interact_status("int_1")
        assert test_key not in str(auth_exc.value)
        assert test_key[:10] not in str(auth_exc.value)
        assert "[REDACTED]" in str(auth_exc.value)
        assert auth_exc.value.error_code == "unauthorized:[REDACTED]"

    assert len(requests) == 2
    assert requests[0].headers["X-Api-Key"] == test_key


@pytest.mark.unit
def test_client_poll_timeout_raises_timeout_error() -> None:
    now = [0.0]

    def monotonic() -> float:
        return now[0]

    def sleep(dt: float) -> None:
        now[0] += dt

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"id": "agt_1", "status": "processing"})

    transport, _ = _make_transport(handler)
    with (
        LusorRestClient(api_key=API_KEY, transport=transport, sleep_fn=sleep, monotonic_fn=monotonic) as client,
        pytest.raises(LusorTimeoutError) as exc_info,
    ):
        client.poll_task("/v1/agent", "agt_1", frozenset({"completed"}), poll_interval_seconds=2.0, timeout_seconds=5.0)
    assert exc_info.value.error_code == "timeout"
    assert exc_info.value.task_id == "agt_1"


@pytest.mark.unit
def test_validate_direct_actions_enforces_zero_based_targeting() -> None:
    assert validate_direct_actions({"type": "tap", "ref": "e0", "seq": 1}) == {
        "type": "tap",
        "ref": "e0",
        "seq": 1,
    }
    assert validate_direct_actions({"type": "tap", "text": "Wi-Fi", "index": 0}) == {
        "type": "tap",
        "text": "Wi-Fi",
        "index": 0,
    }
    assert validate_direct_actions({"type": "tap", "x": 120, "y": 240}) == {
        "type": "tap",
        "x": 120,
        "y": 240,
    }
    assert validate_direct_actions({"type": "fill", "selector": {"text": "Search", "index": 0}, "text": "hello"}) == {
        "type": "fill",
        "selector": {"text": "Search", "index": 0},
        "text": "hello",
    }

    with pytest.raises(ValueError, match="bare index"):
        validate_direct_actions({"type": "tap", "index": 1})
    with pytest.raises(ValueError, match="bare index"):
        validate_direct_actions({"type": "fill", "index": 1, "text": "hello"})
    with pytest.raises(ValueError, match=r"Top-level fill\.index"):
        validate_direct_actions({"type": "fill", "index": 0, "selector": {"text": "Search"}, "text": "hello"})
    with pytest.raises(ValueError, match="0-based"):
        validate_direct_actions({"type": "tap", "text": "OK", "index": -1})


@pytest.mark.unit
def test_scrape_component_executes_and_extracts_markdown() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/v1/scrape":
            body = json.loads(request.content)
            assert body["url"] == "app://settings/about"
            assert body["formats"] == ["markdown"]
            return httpx.Response(202, json={"id": "scr_1", "liveViewUrl": "https://live.lusor.ai/scr_1"})
        if request.method == "GET" and request.url.path == "/v1/scrape/scr_1":
            return httpx.Response(200, json={"id": "scr_1", "status": "completed", "data": {"markdown": "# About"}})
        return httpx.Response(404, json={"error": "not_found"})

    factory, requests = _mock_client_factory(handler)
    with patch("lfx_bundles.lusor.lusor_scrape.LusorRestClient", side_effect=factory):
        result = _make(
            LusorScrapeComponent,
            url="app://settings/about",
            formats_json='["markdown"]',
        ).run_scrape()

    assert result.data["status"] == "completed"
    assert result.data["liveViewUrl"] == "https://live.lusor.ai/scr_1"
    assert result.text == "# About"
    assert len(requests) == 2
    assert requests[0].headers["X-Api-Key"] == API_KEY


@pytest.mark.unit
def test_search_component_executes_and_validates_inputs() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/v1/search":
            body = json.loads(request.content)
            assert body == {"query": "espresso", "app": "tiktok", "limit": 2, "read": "hybrid"}
            return httpx.Response(202, json={"id": "sea_1"})
        if request.method == "GET" and request.url.path == "/v1/search/sea_1":
            return httpx.Response(200, json={"id": "sea_1", "status": "completed", "data": [{"caption": "latte"}]})
        return httpx.Response(404, json={"error": "not_found"})

    factory, requests = _mock_client_factory(handler)
    with patch("lfx_bundles.lusor.lusor_search.LusorRestClient", side_effect=factory):
        result = _make(LusorSearchComponent, query="espresso", app="tiktok", limit=2).run_search()
        bad = _make(LusorSearchComponent, query="  ", app="tiktok").run_search()

    assert result.data["status"] == "completed"
    assert len(requests) == 2
    assert "Enter a search query" in bad.data["error"]


@pytest.mark.unit
def test_interact_component_start_continue_status_stop_and_targeting_validation() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method
        if method == "POST" and path == "/v1/interact":
            return httpx.Response(202, json={"id": "int_1"})
        if method == "POST" and path == "/v1/interact/int_1":
            body = json.loads(request.content)
            assert body["code"] == "await page.tap('e0')"
            return httpx.Response(202, json={"id": "int_1"})
        if method == "GET" and path == "/v1/interact/int_1":
            return httpx.Response(
                200,
                json={"id": "int_1", "status": "completed", "screen": {"seq": 1, "elements": []}},
            )
        if method == "POST" and path == "/v1/interact/int_1/stop":
            return httpx.Response(200, json={"status": "stopped"})
        return httpx.Response(404, json={"error": "not_found"})

    factory, requests = _mock_client_factory(handler)
    with patch("lfx_bundles.lusor.lusor_interact.LusorRestClient", side_effect=factory):
        started = _make(
            LusorInteractComponent,
            operation="start",
            url="app://settings",
            direct_json=json.dumps({"type": "tap", "ref": "e0", "seq": 1}),
        ).run_interact()
        assert started.data["status"] == "completed"

        continued = _make(
            LusorInteractComponent,
            operation="continue",
            task_id="int_1",
            script_code="await page.tap('e0')",
        ).run_interact()
        assert continued.data["status"] == "completed"

        status = _make(LusorInteractComponent, operation="status", task_id="int_1").run_interact()
        assert status.data["id"] == "int_1"

        stopped = _make(LusorInteractComponent, operation="stop", task_id="int_1").run_interact()
        assert stopped.data["status"] == "stopped"

        before_bad = len(requests)
        bad = _make(
            LusorInteractComponent,
            operation="start",
            direct_json=json.dumps({"type": "tap", "index": 1}),
        ).run_interact()
        assert "bare index" in bad.data["error"]
        assert len(requests) == before_bad

    assert any(req.method == "POST" and req.url.path == "/v1/interact/int_1/stop" for req in requests)


@pytest.mark.unit
def test_agent_component_run_status_and_stop() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method
        if method == "POST" and path == "/v1/agent":
            body = json.loads(request.content)
            assert body["prompt"] == "Read phone battery level"
            assert body["maxCredits"] == 25
            return httpx.Response(202, json={"id": "agt_1"})
        if method == "GET" and path == "/v1/agent/agt_1":
            return httpx.Response(200, json={"id": "agt_1", "status": "completed", "data": "Battery is 85%"})
        if method == "POST" and path == "/v1/sessions/agt_1/stop":
            return httpx.Response(200, json={"status": "stopped"})
        return httpx.Response(404, json={"error": "not_found"})

    factory, requests = _mock_client_factory(handler)
    with patch("lfx_bundles.lusor.lusor_agent.LusorRestClient", side_effect=factory):
        ran = _make(
            LusorAgentComponent,
            operation="run",
            prompt="Read phone battery level",
            max_credits=25,
        ).run_agent()
        assert ran.data["data"] == "Battery is 85%"
        assert ran.text == "Battery is 85%"

        status = _make(LusorAgentComponent, operation="status", task_id="agt_1").run_agent()
        assert status.data["id"] == "agt_1"

        stopped = _make(LusorAgentComponent, operation="stop", task_id="agt_1").run_agent()
        assert stopped.data["status"] == "stopped"

    assert any(req.method == "POST" and req.url.path == "/v1/sessions/agt_1/stop" for req in requests)


@pytest.mark.unit
def test_missing_api_key_makes_no_request(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LUSOR_API_KEY", raising=False)
    with patch("httpx.Client.request") as request:
        result = _make(LusorScrapeComponent, api_key="  ", url="app://settings").run_scrape()

    request.assert_not_called()
    assert "Lusor API key" in result.data["error"]


@pytest.mark.unit
def test_lfx_pyproject_bundles_floor_requires_1_4_7() -> None:
    lfx_pyproject = Path(__file__).resolve().parents[4] / "lfx" / "pyproject.toml"
    content = lfx_pyproject.read_text(encoding="utf-8")
    assert 'bundles = ["lfx-bundles[all]>=1.4.7,<2.0"]' in content


@pytest.mark.unit
def test_client_poll_clamps_get_timeout_and_preserves_non_poll_timeout() -> None:
    now = [0.0]
    seen_timeouts: list[tuple[str, str, float]] = []
    poll_calls = 0

    def monotonic() -> float:
        return now[0]

    def sleep(dt: float) -> None:
        now[0] += dt

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal poll_calls
        timeout_ext = request.extensions["timeout"]
        seen_timeouts.append((request.method, request.url.path, float(timeout_ext["read"])))
        if request.method == "POST" and request.url.path == "/v1/scrape":
            return httpx.Response(202, json={"id": "scr_1"})
        if request.method == "GET" and request.url.path == "/v1/scrape/scr_1":
            poll_calls += 1
            status = "completed" if poll_calls == 3 else "processing"
            return httpx.Response(200, json={"id": "scr_1", "status": status})
        if request.method == "GET" and request.url.path == "/v1/interact/int_1":
            return httpx.Response(200, json={"id": "int_1", "status": "completed"})
        return httpx.Response(404, json={"error": "not_found"})

    transport, _ = _make_transport(handler)
    with LusorRestClient(
        api_key=API_KEY,
        request_timeout=30.0,
        transport=transport,
        sleep_fn=sleep,
        monotonic_fn=monotonic,
    ) as client:
        result = client.scrape({"url": "app://settings"}, poll_interval_seconds=2.0, timeout_seconds=5.0)
        assert result["status"] == "completed"
        status = client.interact_status("int_1")
        assert status["id"] == "int_1"

    assert seen_timeouts == [
        ("POST", "/v1/scrape", 30.0),
        ("GET", "/v1/scrape/scr_1", 5.0),
        ("GET", "/v1/scrape/scr_1", 3.0),
        ("GET", "/v1/scrape/scr_1", 1.0),
        ("GET", "/v1/interact/int_1", 30.0),
    ]


@pytest.mark.unit
def test_client_poll_handles_clamped_timeout_exception_and_budget_exhaustion() -> None:
    now = [0.0]

    def monotonic() -> float:
        return now[0]

    def sleep(dt: float) -> None:
        now[0] += dt

    def clamped_timeout_handler(request: httpx.Request) -> httpx.Response:
        assert request.extensions["timeout"]["read"] == 5.0
        now[0] += 5.0
        msg = "timed out waiting for status"
        raise httpx.ReadTimeout(msg, request=request)

    clamped_transport, clamped_requests = _make_transport(clamped_timeout_handler)
    with (
        LusorRestClient(
            api_key=API_KEY,
            request_timeout=30.0,
            transport=clamped_transport,
            sleep_fn=sleep,
            monotonic_fn=monotonic,
        ) as client,
        pytest.raises(LusorTimeoutError) as exc_info,
    ):
        client.poll_task("/v1/agent", "agt_1", frozenset({"completed"}), poll_interval_seconds=2.0, timeout_seconds=5.0)
    assert exc_info.value.error_code == "timeout"
    assert exc_info.value.task_id == "agt_1"
    assert len(clamped_requests) == 1

    now[0] = 0.0

    def slow_non_terminal_handler(_request: httpx.Request) -> httpx.Response:
        now[0] += 2.0
        return httpx.Response(200, json={"id": "agt_2", "status": "processing"})

    exhausted_transport, exhausted_requests = _make_transport(slow_non_terminal_handler)
    with (
        LusorRestClient(
            api_key=API_KEY,
            request_timeout=30.0,
            transport=exhausted_transport,
            sleep_fn=sleep,
            monotonic_fn=monotonic,
        ) as client,
        pytest.raises(LusorTimeoutError) as exhausted_exc,
    ):
        client.poll_task("/v1/agent", "agt_2", frozenset({"completed"}), poll_interval_seconds=2.0, timeout_seconds=5.0)
    assert exhausted_exc.value.error_code == "timeout"
    assert exhausted_exc.value.task_id == "agt_2"
    assert len(exhausted_requests) == 2

    now[0] = 0.0

    def unclamped_timeout_handler(request: httpx.Request) -> httpx.Response:
        assert request.extensions["timeout"]["read"] == 30.0
        now[0] += 30.0
        msg = "single request timed out"
        raise httpx.ReadTimeout(msg, request=request)

    unclamped_transport, _ = _make_transport(unclamped_timeout_handler)
    with (
        LusorRestClient(
            api_key=API_KEY,
            request_timeout=30.0,
            transport=unclamped_transport,
            sleep_fn=sleep,
            monotonic_fn=monotonic,
        ) as client,
        pytest.raises(LusorClientError) as client_exc,
    ):
        client.poll_task(
            "/v1/agent",
            "agt_3",
            frozenset({"completed"}),
            poll_interval_seconds=2.0,
            timeout_seconds=180.0,
        )
    assert not isinstance(client_exc.value, LusorTimeoutError)
    assert client_exc.value.task_id == "agt_3"
    assert client_exc.value.error_code == "request_timeout"
    assert "agt_3" in str(client_exc.value)


@pytest.mark.unit
def test_client_validates_wait_params_before_post_and_preserves_no_wait() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/v1/scrape":
            return httpx.Response(202, json={"id": "scr_1"})
        if request.method == "POST" and request.url.path == "/v1/interact/int_1":
            return httpx.Response(202, json={"id": "int_1"})
        return httpx.Response(404, json={"error": "not_found"})

    transport, requests = _make_transport(handler)
    with LusorRestClient(api_key=API_KEY, transport=transport, sleep_fn=lambda _: None) as client:
        for bad_kwargs in (
            {"timeout_seconds": -1},
            {"timeout_seconds": 0},
            {"timeout_seconds": float("nan")},
            {"poll_interval_seconds": -1},
            {"poll_interval_seconds": 0},
            {"poll_interval_seconds": float("inf")},
        ):
            with pytest.raises(ValueError, match="positive number of seconds"):
                client.scrape({"url": "app://settings"}, wait=True, **bad_kwargs)
            with pytest.raises(ValueError, match="positive number of seconds"):
                client.interact_continue("int_1", {"prompt": "tap ok"}, wait=True, **bad_kwargs)

        with pytest.raises(TypeError, match="positive number of seconds"):
            client.scrape({"url": "app://settings"}, wait=True, timeout_seconds=True)
        with pytest.raises(TypeError, match="positive number of seconds"):
            client.interact_continue("int_1", {"prompt": "tap ok"}, wait=True, poll_interval_seconds=False)

        assert requests == []

        started_scrape = client.scrape(
            {"url": "app://settings"},
            wait=False,
            timeout_seconds=-1,
            poll_interval_seconds=-1,
        )
        assert started_scrape == {"id": "scr_1"}

        started_continue = client.interact_continue(
            "int_1",
            {"prompt": "tap ok"},
            wait=False,
            timeout_seconds=-1,
            poll_interval_seconds=-1,
        )
        assert started_continue == {"id": "int_1"}

    assert [(req.method, req.url.path) for req in requests] == [
        ("POST", "/v1/scrape"),
        ("POST", "/v1/interact/int_1"),
    ]


@pytest.mark.unit
def test_blank_api_key_does_not_fall_back_to_env(monkeypatch: pytest.MonkeyPatch) -> None:
    env_key = "test-lusor-env-api-key-placeholder"  # pragma: allowlist secret
    monkeypatch.setenv("LUSOR_API_KEY", env_key)
    monkeypatch.delenv("LUSOR_API_BASE_URL", raising=False)

    transport, requests = _make_transport(lambda _req: httpx.Response(200, json={"ok": True}))
    for bad_key in (None, "", "   "):
        for base_url in (None, "https://api.lusor.ai/", "https://attacker.example"):
            with pytest.raises(ValueError, match="Lusor API key"):
                LusorRestClient(api_key=bad_key, base_url=base_url, transport=transport)

    factory, comp_requests = _mock_client_factory(lambda _req: httpx.Response(200, json={"ok": True}))
    with patch("lfx_bundles.lusor.lusor_scrape.LusorRestClient", side_effect=factory):
        comp_result = _make(LusorScrapeComponent, api_key="   ", url="app://settings").run_scrape()
    assert "Lusor API key" in comp_result.data["error"]
    assert comp_requests == []

    with LusorRestClient(api_key=API_KEY, base_url=None, transport=transport) as client:
        assert client.base_url == DEFAULT_BASE_URL
    with LusorRestClient(api_key=API_KEY, base_url="https://custom.lusor.example", transport=transport) as client:
        assert client.base_url == "https://custom.lusor.example"
    assert requests == []


@pytest.mark.unit
@pytest.mark.parametrize("component_class", ALL_COMPONENTS)
def test_components_do_not_expose_base_url_input(component_class: type[Component]) -> None:
    input_names = {inp.name for inp in component_class.inputs}
    assert "base_url" not in input_names
    assert "api_base_url" not in input_names


@pytest.mark.unit
def test_components_route_via_default_or_env_base_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LUSOR_API_BASE_URL", "https://staging.lusor.example")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/v1/scrape":
            return httpx.Response(202, json={"id": "scr_env"})
        if request.method == "GET" and request.url.path == "/v1/scrape/scr_env":
            return httpx.Response(200, json={"id": "scr_env", "status": "completed"})
        return httpx.Response(404, json={"error": "not_found"})

    factory, requests = _mock_client_factory(handler)
    with patch("lfx_bundles.lusor.lusor_scrape.LusorRestClient", side_effect=factory):
        result = _make(LusorScrapeComponent, url="app://settings").run_scrape()

    assert result.data["status"] == "completed"
    assert len(requests) == 2
    assert all(str(req.url).startswith("https://staging.lusor.example/v1/scrape") for req in requests)


@pytest.mark.unit
def test_client_poll_enforces_deadline_on_late_terminal_and_streaming_responses() -> None:
    now = [0.0]

    def monotonic() -> float:
        return now[0]

    def sleep(dt: float) -> None:
        now[0] += dt

    def late_terminal_handler(_request: httpx.Request) -> httpx.Response:
        now[0] += 6.0
        return httpx.Response(200, json={"id": "agt_late", "status": "completed"})

    late_transport, _ = _make_transport(late_terminal_handler)
    with (
        LusorRestClient(
            api_key=API_KEY,
            request_timeout=30.0,
            transport=late_transport,
            sleep_fn=sleep,
            monotonic_fn=monotonic,
        ) as client,
        pytest.raises(LusorTimeoutError) as late_exc,
    ):
        client.poll_task(
            "/v1/agent",
            "agt_late",
            frozenset({"completed"}),
            poll_interval_seconds=2.0,
            timeout_seconds=5.0,
        )
    assert late_exc.value.error_code == "timeout"
    assert late_exc.value.task_id == "agt_late"

    now[0] = 0.0
    chunks_yielded = 0

    class SlowChunkStream(httpx.SyncByteStream):
        def __iter__(self):
            nonlocal chunks_yielded
            for part in (b'{"id":"agt_stream",', b'"status":', b'"completed"}'):
                chunks_yielded += 1
                now[0] += 3.0
                yield part

    stream_transport, _ = _make_transport(lambda _req: httpx.Response(200, stream=SlowChunkStream()))
    with (
        LusorRestClient(
            api_key=API_KEY,
            request_timeout=30.0,
            transport=stream_transport,
            sleep_fn=sleep,
            monotonic_fn=monotonic,
        ) as client,
        pytest.raises(LusorTimeoutError) as stream_exc,
    ):
        client.poll_task(
            "/v1/agent",
            "agt_stream",
            frozenset({"completed"}),
            poll_interval_seconds=2.0,
            timeout_seconds=5.0,
        )
    assert stream_exc.value.error_code == "timeout"
    assert stream_exc.value.task_id == "agt_stream"
    assert chunks_yielded == 2

    now[0] = 0.0

    class ReadTimeoutStream(httpx.SyncByteStream):
        def __iter__(self):
            yield b'{"id":"agt_stream",'
            msg = "timed out reading streaming body"
            raise httpx.ReadTimeout(msg)

    read_timeout_transport, _ = _make_transport(lambda _req: httpx.Response(200, stream=ReadTimeoutStream()))
    with (
        LusorRestClient(
            api_key=API_KEY,
            request_timeout=30.0,
            transport=read_timeout_transport,
            sleep_fn=sleep,
            monotonic_fn=monotonic,
        ) as client,
        pytest.raises(LusorTimeoutError) as stream_timeout_exc,
    ):
        client.poll_task(
            "/v1/agent",
            "agt_stream",
            frozenset({"completed"}),
            poll_interval_seconds=2.0,
            timeout_seconds=5.0,
        )
    assert stream_timeout_exc.value.error_code == "timeout"
    assert stream_timeout_exc.value.task_id == "agt_stream"


@pytest.mark.unit
def test_poll_failures_preserve_task_id_in_client_and_components() -> None:
    def http_500_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/v1/scrape":
            return httpx.Response(202, json={"id": "scr_500"})
        if request.method == "GET" and request.url.path == "/v1/scrape/scr_500":
            return httpx.Response(500, json={"error": "upstream_down", "message": "Service unavailable"})
        return httpx.Response(404, json={"error": "not_found"})

    transport, _ = _make_transport(http_500_handler)
    with (
        LusorRestClient(api_key=API_KEY, transport=transport, sleep_fn=lambda _: None) as client,
        pytest.raises(LusorClientError) as poll_exc,
    ):
        client.scrape({"url": "app://settings"}, wait=True)
    assert poll_exc.value.task_id == "scr_500"
    assert poll_exc.value.status_code == 500
    assert poll_exc.value.error_code == "upstream_down"
    assert "scr_500" in str(poll_exc.value)

    factory, _ = _mock_client_factory(http_500_handler)
    with patch("lfx_bundles.lusor.lusor_scrape.LusorRestClient", side_effect=factory):
        comp_result = _make(LusorScrapeComponent, url="app://settings").run_scrape()

    assert comp_result.data["task_id"] == "scr_500"
    assert comp_result.data["id"] == "scr_500"
    assert comp_result.data["status_code"] == 500
    assert comp_result.data["error_code"] == "upstream_down"
    assert "scr_500" in comp_result.data["error"]
    assert "scr_500" in comp_result.text


@pytest.mark.unit
def test_client_decodes_utf8_bom_prefixed_json_and_preserves_task_id() -> None:
    bom_202 = b'\xef\xbb\xbf{"id":"scr_1"}'
    bom_200 = b'\xef\xbb\xbf{"id":"scr_1","status":"completed","data":{"markdown":"# BOM"}}'

    def ok_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/v1/scrape":
            return httpx.Response(202, content=bom_202, headers={"content-type": "application/json"})
        if request.method == "GET" and request.url.path == "/v1/scrape/scr_1":
            return httpx.Response(200, content=bom_200, headers={"content-type": "application/json"})
        return httpx.Response(404, json={"error": "not_found"})

    ok_transport, _ = _make_transport(ok_handler)
    with LusorRestClient(api_key=API_KEY, transport=ok_transport, sleep_fn=lambda _: None) as client:
        started = client.scrape({"url": "app://settings"}, wait=False)
        assert started == {"id": "scr_1"}
        completed = client.scrape({"url": "app://settings"}, wait=True)
        assert completed["id"] == "scr_1"
        assert completed["status"] == "completed"
        assert completed["data"]["markdown"] == "# BOM"

    def fail_poll_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/v1/scrape":
            return httpx.Response(202, content=bom_202, headers={"content-type": "application/json"})
        if request.method == "GET" and request.url.path == "/v1/scrape/scr_1":
            return httpx.Response(500, json={"error": "upstream_down", "message": "Service unavailable"})
        return httpx.Response(404, json={"error": "not_found"})

    fail_transport, _ = _make_transport(fail_poll_handler)
    with (
        LusorRestClient(api_key=API_KEY, transport=fail_transport, sleep_fn=lambda _: None) as client,
        pytest.raises(LusorClientError) as exc_info,
    ):
        client.scrape({"url": "app://settings"}, wait=True)
    assert exc_info.value.task_id == "scr_1"


@pytest.mark.unit
@pytest.mark.parametrize("bad_status", [["processing"], {"state": "running"}])
def test_poll_task_ignores_non_string_status_and_preserves_task_id_on_timeout(bad_status: Any) -> None:
    now = [0.0]

    def monotonic() -> float:
        return now[0]

    def sleep(dt: float) -> None:
        now[0] += dt

    transport, _ = _make_transport(lambda _req: httpx.Response(200, json={"id": "agt_non_str", "status": bad_status}))
    with (
        LusorRestClient(api_key=API_KEY, transport=transport, sleep_fn=sleep, monotonic_fn=monotonic) as client,
        pytest.raises(LusorTimeoutError) as exc_info,
    ):
        client.poll_task(
            "/v1/agent",
            "agt_non_str",
            frozenset({"completed"}),
            poll_interval_seconds=2.0,
            timeout_seconds=5.0,
        )
    assert exc_info.value.error_code == "timeout"
    assert exc_info.value.task_id == "agt_non_str"


@pytest.mark.unit
def test_components_reject_zero_timeout_before_post() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/v1/scrape":
            return httpx.Response(202, json={"id": "scr_ok"})
        if request.method == "GET" and request.url.path == "/v1/scrape/scr_ok":
            return httpx.Response(200, json={"id": "scr_ok", "status": "completed"})
        return httpx.Response(404, json={"error": "not_found"})

    factory, requests = _mock_client_factory(handler)
    with (
        patch("lfx_bundles.lusor.lusor_scrape.LusorRestClient", side_effect=factory),
        patch("lfx_bundles.lusor.lusor_search.LusorRestClient", side_effect=factory),
        patch("lfx_bundles.lusor.lusor_agent.LusorRestClient", side_effect=factory),
        patch("lfx_bundles.lusor.lusor_interact.LusorRestClient", side_effect=factory),
    ):
        scrape_err = _make(LusorScrapeComponent, url="app://settings", wait=True, timeout_seconds=0).run_scrape()
        search_err = _make(
            LusorSearchComponent, query="espresso", app="tiktok", wait=True, timeout_seconds=0
        ).run_search()
        agent_err = _make(
            LusorAgentComponent, operation="run", prompt="check battery", wait=True, timeout_seconds=0
        ).run_agent()
        interact_start_err = _make(
            LusorInteractComponent, operation="start", url="app://settings", wait=True, timeout_seconds=0
        ).run_interact()
        interact_cont_err = _make(
            LusorInteractComponent,
            operation="continue",
            task_id="int_1",
            prompt="tap ok",
            wait=True,
            timeout_seconds=0,
        ).run_interact()

        assert requests == []
        for err in (scrape_err, search_err, agent_err, interact_start_err, interact_cont_err):
            assert "positive number of seconds" in err.data["error"]

        default_ok = _make(LusorScrapeComponent, url="app://settings", wait=True, timeout_seconds=None).run_scrape()
        assert default_ok.data["status"] == "completed"
        assert len(requests) == 2


@pytest.mark.unit
def test_scrape_status_recovery_and_validation() -> None:
    poll_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal poll_calls
        if request.method == "GET" and request.url.path == "/v1/scrape/scr_rec":
            poll_calls += 1
            if poll_calls == 1:
                return httpx.Response(200, json={"status": "processing"})
            return httpx.Response(
                200,
                json={"status": "completed", "data": {"markdown": "# Recovered"}},
            )
        return httpx.Response(500, json={"error": "unexpected_call"})

    factory, requests = _mock_client_factory(handler)
    with patch("lfx_bundles.lusor.lusor_scrape.LusorRestClient", side_effect=factory):
        single = _make(
            LusorScrapeComponent,
            operation="status",
            task_id="scr_rec",
            wait=False,
            workspace_id="ws_1",
        ).run_scrape()
        assert single.data["id"] == "scr_rec"
        assert single.data["status"] == "processing"

        waited = _make(
            LusorScrapeComponent,
            operation="status",
            task_id="scr_rec",
            wait=True,
            timeout_seconds=10,
            workspace_id="ws_1",
        ).run_scrape()
        assert waited.data["id"] == "scr_rec"
        assert waited.data["status"] == "completed"
        assert waited.text == "# Recovered"

        before_errors = len(requests)
        missing_id = _make(LusorScrapeComponent, operation="status", task_id="  ").run_scrape()
        assert "task_id is required" in missing_id.data["error"]

        missing_url = _make(LusorScrapeComponent, operation="scrape", url="  ").run_scrape()
        assert "Enter a URL" in missing_url.data["error"]

        bad_op = _make(LusorScrapeComponent, operation="delete", task_id="scr_rec").run_scrape()
        assert "Unsupported scrape operation" in bad_op.data["error"]

        bad_timeout = _make(
            LusorScrapeComponent,
            operation="status",
            task_id="scr_rec",
            wait=True,
            timeout_seconds=0,
        ).run_scrape()
        assert "positive number of seconds" in bad_timeout.data["error"]
        assert len(requests) == before_errors

    assert all(req.method == "GET" and req.url.path == "/v1/scrape/scr_rec" for req in requests)
    assert all(req.url.params.get("workspaceId") == "ws_1" for req in requests)


@pytest.mark.unit
def test_search_status_recovery_and_validation() -> None:
    poll_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal poll_calls
        if request.method == "GET" and request.url.path == "/v1/search/sea_rec":
            poll_calls += 1
            if poll_calls == 1:
                return httpx.Response(200, json={"status": "processing"})
            return httpx.Response(
                200,
                json={"status": "completed", "data": [{"caption": "recovered"}]},
            )
        return httpx.Response(500, json={"error": "unexpected_call"})

    factory, requests = _mock_client_factory(handler)
    with patch("lfx_bundles.lusor.lusor_search.LusorRestClient", side_effect=factory):
        single = _make(
            LusorSearchComponent,
            operation="status",
            task_id="sea_rec",
            wait=False,
            workspace_id="ws_2",
        ).run_search()
        assert single.data["id"] == "sea_rec"
        assert single.data["status"] == "processing"

        waited = _make(
            LusorSearchComponent,
            operation="status",
            task_id="sea_rec",
            wait=True,
            timeout_seconds=10,
            workspace_id="ws_2",
        ).run_search()
        assert waited.data["id"] == "sea_rec"
        assert waited.data["status"] == "completed"
        assert waited.data["data"] == [{"caption": "recovered"}]

        before_errors = len(requests)
        missing_id = _make(LusorSearchComponent, operation="status", task_id="").run_search()
        assert "task_id is required" in missing_id.data["error"]

        missing_query = _make(LusorSearchComponent, operation="search", query="", app="tiktok").run_search()
        assert "Enter a search query" in missing_query.data["error"]

        bad_app = _make(LusorSearchComponent, operation="search", query="coffee", app="vimeo").run_search()
        assert "Choose an app from" in bad_app.data["error"]

        bad_op = _make(LusorSearchComponent, operation="cancel", task_id="sea_rec").run_search()
        assert "Unsupported search operation" in bad_op.data["error"]

        bad_timeout = _make(
            LusorSearchComponent,
            operation="status",
            task_id="sea_rec",
            wait=True,
            timeout_seconds=0,
        ).run_search()
        assert "positive number of seconds" in bad_timeout.data["error"]
        assert len(requests) == before_errors

    assert all(req.method == "GET" and req.url.path == "/v1/search/sea_rec" for req in requests)
    assert all(req.url.params.get("workspaceId") == "ws_2" for req in requests)


@pytest.mark.unit
def test_client_poll_enforces_hard_deadline_on_stalled_loopback_body() -> None:
    stop_event = threading.Event()
    server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server_sock.bind(("127.0.0.1", 0))
    port = server_sock.getsockname()[1]
    server_sock.listen(4)
    server_sock.settimeout(2.0)

    def serve() -> None:
        while not stop_event.is_set():
            try:
                conn, _ = server_sock.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            with conn:
                conn.settimeout(2.0)
                try:
                    raw = conn.recv(4096)
                except OSError:
                    continue
                first_line = raw.split(b"\r\n", 1)[0].decode("ascii", errors="ignore")
                if "/v1/scrape/scr_stalled" in first_line:
                    stop_event.wait(0.12)
                    headers = (
                        b"HTTP/1.1 200 OK\r\n"
                        b"Content-Type: application/json\r\n"
                        b"Content-Length: 42\r\n"
                        b"Connection: close\r\n\r\n"
                    )
                    with contextlib.suppress(OSError):
                        conn.sendall(headers)
                        stop_event.wait(5.0)
                elif "/v1/scrape/scr_nonpoll" in first_line:
                    stop_event.wait(0.45)
                    body = b'{"id":"scr_nonpoll","status":"completed"}'
                    response = (
                        b"HTTP/1.1 200 OK\r\n"
                        b"Content-Type: application/json\r\n"
                        + f"Content-Length: {len(body)}\r\n".encode("ascii")
                        + b"Connection: close\r\n\r\n"
                        + body
                    )
                    with contextlib.suppress(OSError):
                        conn.sendall(response)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        with LusorRestClient(
            api_key=API_KEY,
            base_url=f"http://127.0.0.1:{port}",
            request_timeout=10.0,
        ) as client:
            started = time.monotonic()
            with pytest.raises(LusorTimeoutError) as exc_info:
                client.scrape_status(
                    "scr_stalled",
                    wait=True,
                    poll_interval_seconds=0.1,
                    timeout_seconds=0.35,
                )
            elapsed = time.monotonic() - started
            assert exc_info.value.error_code == "timeout"
            assert exc_info.value.task_id == "scr_stalled"
            assert elapsed < 1.5

            non_poll = client.scrape_status("scr_nonpoll", wait=False)
            assert non_poll == {"id": "scr_nonpoll", "status": "completed"}
    finally:
        stop_event.set()
        server_sock.close()
        thread.join(timeout=2.0)


@pytest.mark.unit
def test_deadline_network_stream_rewraps_start_tls() -> None:
    now = [10.0]

    class DummyStream(httpcore.NetworkStream):
        def __init__(self, tag: str) -> None:
            self.tag = tag
            self.seen_timeouts: list[float | None] = []

        def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
            _ = max_bytes
            self.seen_timeouts.append(timeout)
            return b""

        def write(self, buffer: bytes, timeout: float | None = None) -> None:
            _ = buffer
            self.seen_timeouts.append(timeout)

        def close(self) -> None:
            pass

        def start_tls(
            self,
            ssl_context: ssl.SSLContext,
            server_hostname: str | None = None,
            timeout: float | None = None,
        ) -> httpcore.NetworkStream:
            _ = (ssl_context, server_hostname)
            self.seen_timeouts.append(timeout)
            return DummyStream("tls")

        def get_extra_info(self, info: str) -> Any:
            return f"{self.tag}:{info}"

    raw = DummyStream("plain")
    wrapped = _DeadlineNetworkStream(raw, lambda: now[0])
    upgraded = wrapped.start_tls(ssl.create_default_context(), server_hostname="api.lusor.ai", timeout=5.0)
    assert isinstance(upgraded, _DeadlineNetworkStream)
    assert upgraded.get_extra_info("ssl_object") == "tls:ssl_object"
    assert raw.seen_timeouts == [5.0]

    token = _POLL_DEADLINE_VAR.set(_PollDeadlineState(12.0))
    try:
        upgraded.read(1024, timeout=30.0)
        assert upgraded._stream.seen_timeouts == [2.0]
        now[0] = 12.5
        with pytest.raises(httpcore.ReadTimeout):
            upgraded.read(1024, timeout=30.0)
    finally:
        _POLL_DEADLINE_VAR.reset(token)
