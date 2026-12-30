"""Unit tests for the Bright Data components with mocked HTTP calls.

Requests are intercepted at ``httpx.Client.request``, so the tests exercise the
real endpoints, headers, payloads and error handling of the client.
"""

from __future__ import annotations

import contextlib
import threading
import time
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from lfx.base.tools.component_tool import ComponentToolkit
from lfx.custom.custom_component.component import Component
from lfx_bundles.brightdata import brightdata_common, brightdata_scraper_api
from lfx_bundles.brightdata.brightdata_common import API_BASE_URL, REQUEST_BASE_URL, BrightDataAPIError
from lfx_bundles.brightdata.brightdata_find_scrapers import BrightDataFindScrapersComponent
from lfx_bundles.brightdata.brightdata_read_page import BrightDataReadPageComponent
from lfx_bundles.brightdata.brightdata_run_scraper import BrightDataRunScraperComponent
from lfx_bundles.brightdata.brightdata_scraper_results import BrightDataScraperResultsComponent
from lfx_bundles.brightdata.brightdata_search import BrightDataSearchComponent

# Placeholder credential for the mocked API (not a real key).
API_KEY = "test-brightdata-api-key-placeholder"  # pragma: allowlist secret
PRODUCTS_ID = "gd_products1"
# The fixture below replaces the loader, so keep the real one for its own test.
_load_catalog = brightdata_scraper_api.load_catalog

ALL_COMPONENTS = [
    BrightDataSearchComponent,
    BrightDataReadPageComponent,
    BrightDataFindScrapersComponent,
    BrightDataRunScraperComponent,
    BrightDataScraperResultsComponent,
]

CATALOG = [
    {"scraper_id": "gd_reviews1", "name": "Amazon Reviews", "domain": "amazon.com", "methods": ["collect_by_url"]},
    {"scraper_id": PRODUCTS_ID, "name": "Amazon products", "domain": "amazon.com", "methods": ["collect_by_url"]},
    {"scraper_id": "gd_adorama1", "name": "Adorama products", "domain": "adorama.com", "methods": ["collect_by_url"]},
    {"scraper_id": "gd_jobs1", "name": "LinkedIn job listings", "domain": "linkedin.com", "methods": []},
]
DETAILS = {
    "id": PRODUCTS_ID,
    "scrapers": {
        "collect_by_url": {
            "input_schema": [{"name": "url", "type": "url", "required": True}, {"name": "zipcode", "type": "text"}],
            "sample_input": [{"url": "https://www.amazon.com/dp/1"}, {"url": "https://www.amazon.com/dp/2"}],
        },
        "discover_by_keyword": {
            "input_schema": [{"name": "keyword", "type": "text", "required": True}],
            "sample_input": [{"keyword": "mug"}],
        },
    },
}
URL_INPUTS = '[{"url": "https://www.amazon.com/dp/1"}]'


def _response(status_code: int = 200, *, json_body: Any = None, text: str | None = None, headers=None):
    request = httpx.Request("GET", API_BASE_URL)
    if text is not None:
        return httpx.Response(status_code, text=text, headers=headers, request=request)
    return httpx.Response(status_code, json=json_body, headers=headers, request=request)


def _make(component_class: type[Component], **values) -> Any:
    component = component_class()
    component.set(**{"api_key": API_KEY, **values})
    return component


@contextlib.contextmanager
def _mock_api(*responses):
    """Serve the responses in order to both httpx clients, and record every request in one mock."""
    with patch("httpx.Client.request", side_effect=list(responses)) as request:

        async def async_request(_client, *args, **kwargs):
            return request(*args, **kwargs)

        with patch("httpx.AsyncClient.request", async_request):
            yield request


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    """Never sleep, and serve the scraper catalog from memory."""
    monkeypatch.setattr(brightdata_common.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(brightdata_scraper_api, "load_catalog", lambda: CATALOG)


@pytest.mark.unit
@pytest.mark.parametrize("component_class", ALL_COMPONENTS)
def test_input_names_do_not_shadow_component_attributes(component_class: type[Component]) -> None:
    shadowed = [inp.name for inp in component_class.inputs if hasattr(Component, inp.name)]
    assert not shadowed, f"{component_class.__name__} inputs shadow Component attributes: {shadowed}"


@pytest.mark.unit
@pytest.mark.parametrize("component_class", ALL_COMPONENTS)
def test_metadata(component_class: type[Component]) -> None:
    component = component_class()
    assert component.icon == "Brightdata"
    assert component.documentation.startswith("https://docs.brightdata.com")
    api_key = next(inp for inp in component_class.inputs if inp.name == "api_key")
    assert api_key.required is True


@pytest.mark.unit
def test_tool_names_and_required_arguments() -> None:
    required = {}
    for component_class in ALL_COMPONENTS:
        (tool,) = ComponentToolkit(component=_make(component_class)).get_tools()
        required[tool.name] = tool.args_schema.model_json_schema()["required"]
    assert required == {
        "search_web": ["query"],
        "read_page": ["url"],
        "find_scrapers": ["query"],
        "run_scraper": ["scraper", "scraper_inputs"],
        "read_scraper_results": ["snapshot_id"],
    }


@pytest.mark.unit
class TestClient:
    def test_missing_key_makes_no_request(self) -> None:
        with _mock_api() as request:
            data = _make(BrightDataSearchComponent, api_key="  ", query="langflow").search_web()
        request.assert_not_called()
        assert "Enter a Bright Data API key" in data[0].data["error"]

    def test_malformed_key_is_not_echoed(self) -> None:
        with _mock_api() as request:
            data = _make(BrightDataSearchComponent, api_key="kéy with spaces", query="langflow").search_web()
        request.assert_not_called()
        assert "kéy" not in data[0].data["error"]

    def test_redirects_are_not_followed(self) -> None:
        real_client = httpx.Client
        with (
            patch.object(brightdata_common.httpx, "Client", side_effect=real_client) as client,
            _mock_api(_response(text="# Page")),
        ):
            _make(BrightDataReadPageComponent, url="https://example.com").read_page()
        assert client.call_args.kwargs["follow_redirects"] is False

    @pytest.mark.parametrize("prefix", ["Bad token ", "x" * 290])
    def test_key_is_redacted_from_errors(self, prefix: str) -> None:
        with _mock_api(_response(401, text=prefix + API_KEY)):
            page = _make(BrightDataReadPageComponent, url="https://example.com").read_page()
        assert "rejected the API key (401)" in page.data["error"]
        assert API_KEY[:8] not in page.data["error"]

    def test_timeout_and_connection_errors_are_returned(self) -> None:
        for exc, expected in ((httpx.ReadTimeout("slow"), "did not answer"), (httpx.ConnectError("no"), "reach")):
            with _mock_api(exc):
                page = _make(BrightDataReadPageComponent, url="https://example.com").read_page()
            assert expected in page.data["error"]


@pytest.mark.unit
class TestZones:
    MISSING = "Access denied: zone_not_found"

    def test_default_zone_is_created_and_the_request_repeated(self) -> None:
        with _mock_api(_response(403, text=self.MISSING), _response(json_body={}), _response(text="# Page")) as request:
            page = _make(BrightDataReadPageComponent, url="https://example.com").read_page()
        assert page.data["content"] == "# Page"
        assert request.call_args_list[1].args == ("POST", f"{API_BASE_URL}/zone")
        assert request.call_args_list[1].kwargs["json"] == {
            "zone": {"name": "langflow_unlocker", "type": "unblocker"},
            "plan": {"type": "unblocker"},
        }

    def test_new_zone_that_is_not_ready_yet_is_retried(self) -> None:
        missing = [_response(403, text=self.MISSING) for _ in range(3)]
        with _mock_api(missing[0], _response(json_body={}), *missing[1:], _response(text="# Page")):
            page = _make(BrightDataReadPageComponent, url="https://example.com").read_page()
        assert page.data["content"] == "# Page"

    def test_zone_that_already_exists_is_used(self) -> None:
        responses = _response(403, text=self.MISSING), _response(409, text="duplicate"), _response(text="# Page")
        with _mock_api(*responses):
            page = _make(BrightDataReadPageComponent, url="https://example.com").read_page()
        assert page.data["content"] == "# Page"

    def test_key_that_may_not_create_zones_explains_the_fix(self) -> None:
        with _mock_api(_response(403, text=self.MISSING), _response(403, text="lacks permissions")):
            page = _make(BrightDataReadPageComponent, url="https://example.com").read_page()
        assert "admin permissions" in page.data["error"]
        assert "verified business email" in page.data["error"]

    def test_chosen_zone_is_never_created(self) -> None:
        with _mock_api(_response(403, text=self.MISSING)) as request:
            page = _make(BrightDataReadPageComponent, url="https://example.com", zone="mine").read_page()
        assert request.call_count == 1
        assert "'mine' does not exist" in page.data["error"]


@pytest.mark.unit
class TestSearch:
    ORGANIC = (
        {"title": "Langflow", "link": "https://www.langflow.org/?a=1&srsltid=x", "description": "Build agents."},
        {
            "title": "Hidden",
            "link": "https://www.google.com/goto?url=abc",
            "display_link": "https://www.docs.example.com > page",
            "description": "",
        },
    )

    def test_google_request_and_results(self) -> None:
        with _mock_api(_response(json_body={"organic": self.ORGANIC})) as request:
            data = _make(BrightDataSearchComponent, query="langflow agents", country="US").search_web()
        assert request.call_args.args == ("POST", f"{REQUEST_BASE_URL}/request")
        assert request.call_args.kwargs["headers"]["Authorization"] == f"Bearer {API_KEY}"
        payload = request.call_args.kwargs["json"]
        assert payload["zone"] == "langflow_serp"
        assert payload["url"] == "https://www.google.com/search?q=langflow+agents&brd_json=1&gl=us"
        assert data[0].data == {
            "title": "Langflow",
            "url": "https://www.langflow.org/?a=1",
            "description": "Build agents.",
            "source": "langflow.org",
            "is_direct_url": True,
            "engine": "Google",
        }
        assert data[0].get_text() == "Build agents."
        assert data[1].data["is_direct_url"] is False
        assert data[1].data["source"] == "docs.example.com"

    def test_automatic_falls_back_to_bing(self) -> None:
        blocked = _response(text="", headers={"x-brd-error": "captcha found"})
        with _mock_api(blocked, _response(json_body={"organic": self.ORGANIC[:1]})) as request:
            data = _make(BrightDataSearchComponent, query="langflow").search_web()
        assert request.call_args.kwargs["json"]["data_format"] == "parsed_bing"
        assert data[0].data["engine"] == "Bing"

    def test_both_engines_failing_reports_both_reasons(self) -> None:
        blocked = [_response(text="", headers={"x-brd-error": reason}) for reason in ("captcha found", "bing down")]
        with _mock_api(*blocked):
            error = _make(BrightDataSearchComponent, query="langflow").search_web()[0].data["error"]
        assert "captcha found" in error
        assert "bing down" in error

    @pytest.mark.parametrize(("engine", "status"), [("Google", 500), ("Automatic", 402)])
    def test_no_fallback_for_a_chosen_engine_or_an_account_error(self, engine: str, status: int) -> None:
        with _mock_api(_response(status, text="no")) as request:
            data = _make(BrightDataSearchComponent, query="langflow", engine=engine).search_web()
        assert request.call_count == 1
        assert str(status) in data[0].data["error"]

    def test_max_results_is_limited(self) -> None:
        organic = [{"title": str(i), "link": f"https://example.com/{i}"} for i in range(20)]
        for requested, expected in ((3, 3), (50, 10)):
            with _mock_api(_response(json_body={"organic": organic})):
                data = _make(BrightDataSearchComponent, query="x", max_results=requested).search_web()
            assert len(data) == expected

    @pytest.mark.parametrize("values", [{"query": "  "}, {"query": "x", "country": "usa"}])
    def test_invalid_input_makes_no_request(self, values: dict) -> None:
        with _mock_api() as request:
            data = _make(BrightDataSearchComponent, **values).search_web()
        request.assert_not_called()
        assert data[0].data["error"]

    def test_an_agent_sees_the_urls(self) -> None:
        (tool,) = ComponentToolkit(component=_make(BrightDataSearchComponent)).get_tools()
        call = {"type": "tool_call", "id": "1", "name": "search_web", "args": {"query": "langflow"}}
        with _mock_api(_response(json_body={"organic": self.ORGANIC})):
            message = tool.invoke(call)
        assert "https://www.langflow.org/?a=1" in message.content


@pytest.mark.unit
class TestReadPage:
    def test_markdown_and_html_requests(self) -> None:
        for page_format, data_format in (("Markdown", "markdown"), ("HTML", None)):
            with _mock_api(_response(text="content")) as request:
                component = _make(BrightDataReadPageComponent, url="https://example.com", page_format=page_format)
                page = component.read_page()
            assert request.call_args.kwargs["json"].get("data_format") == data_format
            assert page.data == {"url": "https://example.com", "content": "content"}

    def test_empty_page_is_tried_twice(self) -> None:
        with _mock_api(_response(text=""), _response(text="# Page")) as request:
            page = _make(BrightDataReadPageComponent, url="https://example.com").read_page()
        assert request.call_count == 2
        assert page.data["content"] == "# Page"

    @pytest.mark.parametrize(
        ("headers", "expected", "calls"),
        [
            ({"x-brd-error-code": "dns_failed"}, "does not exist", 1),
            ({"x-brd-status-code": "404"}, "was not found (404)", 1),
            ({"x-brd-error": "Blocked by site"}, "Blocked by site", 2),
            ({"x-brd-status-code": "500"}, "the site answered 500", 2),
        ],
    )
    def test_failed_pages_are_never_returned_as_content(self, headers: dict, expected: str, calls: int) -> None:
        # Bright Data can repeat its error message as the body of a 200 response.
        body = headers.get("x-brd-error", "Not found")
        with _mock_api(*[_response(text=body, headers=headers) for _ in range(2)]) as request:
            page = _make(BrightDataReadPageComponent, url="https://example.com").read_page()
        assert request.call_count == calls
        assert expected in page.data["error"]
        assert "content" not in page.data

    @pytest.mark.parametrize("url", ["example.com", "ftp://example.com", "https://www.google.com/goto?url=abc"])
    def test_unreadable_url_makes_no_request(self, url: str) -> None:
        with _mock_api() as request:
            page = _make(BrightDataReadPageComponent, url=url).read_page()
        request.assert_not_called()
        assert page.data["error"]


@pytest.mark.unit
class TestFindScrapers:
    @pytest.mark.parametrize(
        ("query", "expected"),
        [
            ("amazon products", [PRODUCTS_ID, "gd_reviews1"]),
            ("https://www.amazon.com/dp/1 reviews", ["gd_reviews1", PRODUCTS_ID]),
            ("ama", ["gd_reviews1", PRODUCTS_ID, "gd_adorama1"]),
            ("jobs", ["gd_jobs1"]),
            ("", ["gd_reviews1", PRODUCTS_ID, "gd_jobs1"]),
            ("nothing-like-this", []),
        ],
    )
    def test_ranking(self, query: str, expected: list[str]) -> None:
        found = [scraper["scraper_id"] for scraper in brightdata_scraper_api.search_catalog(query, 10)]
        assert found[: len(expected)] == expected
        assert bool(found) == bool(expected)

    def test_returns_what_run_scraper_needs(self) -> None:
        with _mock_api(_response(json_body=DETAILS)):
            result = _make(BrightDataFindScrapersComponent, query="amazon products", max_scrapers=1).find_scrapers()
        assert result.data["count"] == 1
        scraper = result.data["scrapers"][0]
        assert scraper["scraper_id"] == PRODUCTS_ID
        assert scraper["methods"]["collect_by_url"] == {
            "input_fields": [
                {"name": "url", "type": "url", "required": True},
                {"name": "zipcode", "type": "text", "required": False},
            ],
            "sample_input": [{"url": "https://www.amazon.com/dp/1"}],
        }

    def test_empty_catalog_is_an_error(self, monkeypatch) -> None:
        monkeypatch.setattr(brightdata_scraper_api, "load_catalog", _load_catalog)
        monkeypatch.setattr(brightdata_scraper_api, "_catalog_cache", {"scrapers": [], "loaded_at": 0.0})
        with patch("httpx.get", return_value=_response(json_body={"scrapers": []})):
            result = _make(BrightDataFindScrapersComponent, query="amazon").find_scrapers()
        assert "came back empty" in result.data["error"]

    def test_no_match_suggests_reading_the_page(self) -> None:
        result = _make(BrightDataFindScrapersComponent, query="nothing-like-this").find_scrapers()
        assert result.data["count"] == 0
        assert "Read Page" in result.data["message"]


@pytest.mark.unit
class TestRunScraper:
    def test_collect_run_returns_records_and_errors(self) -> None:
        rows = [{"title": "Mug"}, {"error": "dead page", "error_code": "dead_page"}]
        responses = (
            _response(json_body=DETAILS),
            _response(json_body={"snapshot_id": "sd_1"}),
            _response(202, json_body={"status": "running"}),
            _response(json_body=rows),
        )
        with _mock_api(*responses) as request:
            component = _make(
                BrightDataRunScraperComponent,
                scraper=f"Amazon products (amazon.com) {PRODUCTS_ID}",
                scraper_inputs=URL_INPUTS,
            )
            result = component.run_scraper()
        trigger = request.call_args_list[1]
        assert trigger.args == ("POST", f"{API_BASE_URL}/datasets/v3/trigger")
        assert trigger.kwargs["params"] == {"dataset_id": PRODUCTS_ID, "include_errors": "true"}
        assert trigger.kwargs["json"] == [{"url": "https://www.amazon.com/dp/1"}]
        assert result.data == {
            "snapshot_id": "sd_1",
            "status": "ready",
            "record_count": 1,
            "error_count": 1,
            "records": rows[:1],
            "errors": rows[1:],
        }

    def test_discover_run_sends_the_limit(self) -> None:
        responses = _response(json_body=DETAILS), _response(json_body={"snapshot_id": "sd_1"})
        with _mock_api(*responses) as request:
            result = _make(
                BrightDataRunScraperComponent,
                scraper=PRODUCTS_ID,
                method="discover_by_keyword",
                scraper_inputs='{"keyword": "mug"}',
                limit_per_input=3,
                wait_seconds=0,
            ).run_scraper()
        params = request.call_args.kwargs["params"]
        assert (params["type"], params["discover_by"], params["limit_per_input"]) == ("discover_new", "keyword", "3")
        assert result.data["status"] == "running"
        assert "sd_1" in result.get_text()

    @pytest.mark.parametrize(
        ("values", "expected"),
        [
            ({"scraper": "amazon", "scraper_inputs": URL_INPUTS}, "Choose a scraper"),
            ({"scraper_inputs": "not json"}, "valid JSON"),
            ({"scraper_inputs": "[]"}, "at least one object"),
            ({"scraper_inputs": '["https://example.com"]'}, "at least one object"),
            ({"scraper_inputs": '[{"zipcode": "10001"}]'}, "Input 1 is missing url"),
            ({"scraper_inputs": URL_INPUTS, "method": "nope"}, "no method 'nope'"),
        ],
    )
    def test_invalid_input_never_starts_a_run(self, values: dict, expected: str) -> None:
        with _mock_api(_response(json_body=DETAILS)) as request:
            result = _make(BrightDataRunScraperComponent, **{"scraper": PRODUCTS_ID, **values}).run_scraper()
        assert all("trigger" not in call.args[1] for call in request.call_args_list)
        assert expected in result.data["error"]

    def test_temporary_error_while_waiting_does_not_lose_the_run(self) -> None:
        responses = (
            _response(json_body=DETAILS),
            _response(json_body={"snapshot_id": "sd_1"}),
            _response(503, text="busy"),
            _response(json_body={"title": "Mug"}),
        )
        with _mock_api(*responses):
            result = _make(BrightDataRunScraperComponent, scraper=PRODUCTS_ID, scraper_inputs=URL_INPUTS).run_scraper()
        assert result.data["records"] == [{"title": "Mug"}]

    @pytest.mark.parametrize(
        ("wait_seconds", "expected_limits"),
        [(5, []), (6, [1.0]), (20, [15.0]), (90, [85.0])],
    )
    def test_slow_status_checks_do_not_outlast_the_wait(
        self, monkeypatch, wait_seconds: int, expected_limits: list[float]
    ) -> None:
        clock = SimpleNamespace(now=0.0)
        clock.monotonic = lambda: clock.now
        clock.sleep = lambda seconds: setattr(clock, "now", clock.now + seconds)
        limits = []

        def slow_get_run(_api_key, _snapshot_id, seconds):
            limits.append(seconds)
            clock.now += seconds
            msg = "Bright Data did not answer."
            raise BrightDataAPIError(msg)

        monkeypatch.setattr(brightdata_scraper_api, "time", clock)
        monkeypatch.setattr(brightdata_scraper_api, "get_run_within", slow_get_run)
        run = brightdata_scraper_api.wait_for_run(API_KEY, "sd_1", wait_seconds)
        assert run["status"] == "running"
        assert run["snapshot_id"] == "sd_1"
        assert limits == expected_limits
        assert clock.now == wait_seconds

    def test_slow_chunked_response_is_cancelled_at_the_limit(self, monkeypatch) -> None:
        stop = threading.Event()
        disconnected = threading.Event()

        class SlowHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self) -> None:
                self.send_response(200)
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                # Each chunk arrives well within the timeout, but the whole response takes 5 seconds.
                try:
                    for chunk in [b"["] + [b" "] * 48 + [b"]"]:
                        self.wfile.write(b"1\r\n" + chunk + b"\r\n")
                        if stop.wait(0.1):
                            return
                    self.wfile.write(b"0\r\n\r\n")
                except OSError:
                    disconnected.set()

            def log_message(self, *_args) -> None:
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), SlowHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        monkeypatch.setenv("NO_PROXY", "127.0.0.1")
        monkeypatch.setattr(brightdata_common, "API_BASE_URL", f"http://127.0.0.1:{server.server_port}")
        monkeypatch.setattr(brightdata_scraper_api, "POLL_INTERVAL_SECONDS", 0.0)
        try:
            started = time.monotonic()
            run = brightdata_scraper_api.wait_for_run(API_KEY, "sd_1", 1)
            elapsed = time.monotonic() - started
            # The request must end with the wait, not continue in the background.
            assert disconnected.wait(2)
        finally:
            stop.set()
            server.shutdown()
            server.server_close()
        assert run["status"] == "running"
        assert run["snapshot_id"] == "sd_1"
        assert elapsed < 3

    def test_permanent_error_while_waiting_names_the_run(self) -> None:
        responses = (
            _response(json_body=DETAILS),
            _response(json_body={"snapshot_id": "sd_1"}),
            _response(402, text="no balance"),
        )
        with _mock_api(*responses):
            result = _make(BrightDataRunScraperComponent, scraper=PRODUCTS_ID, scraper_inputs=URL_INPUTS).run_scraper()
        assert "sd_1" in result.data["error"]


@pytest.mark.unit
class TestRunScraperOptions:
    @staticmethod
    def _config(**values) -> dict:
        names = ("api_key", "scraper_search", "scraper", "method", "scraper_inputs")
        return {name: {"value": values.get(name, ""), "options": [], "info": ""} for name in names}

    async def test_search_fills_the_scraper_list(self) -> None:
        component = _make(BrightDataRunScraperComponent)
        config = await component.update_build_config(self._config(), "amazon", "scraper_search")
        assert f"Amazon products (amazon.com) {PRODUCTS_ID}" in config["scraper"]["options"]

    async def test_choosing_a_scraper_fills_the_method_and_an_example(self) -> None:
        component = _make(BrightDataRunScraperComponent)
        with _mock_api(_response(json_body=DETAILS)):
            config = await component.update_build_config(self._config(api_key=API_KEY), PRODUCTS_ID, "scraper")
        assert config["method"]["options"] == ["collect_by_url", "discover_by_keyword"]
        assert config["method"]["value"] == "collect_by_url"
        assert "https://www.amazon.com/dp/1" in config["scraper_inputs"]["value"]
        assert "url (required), zipcode" in config["scraper_inputs"]["info"]

    async def test_refresh_keeps_inputs_the_user_typed(self) -> None:
        component = _make(BrightDataRunScraperComponent)
        with _mock_api(*[_response(json_body=DETAILS) for _ in range(3)]):
            config = await component.update_build_config(self._config(api_key=API_KEY), PRODUCTS_ID, "scraper")
            config["scraper"]["value"] = PRODUCTS_ID
            config["scraper_inputs"]["value"] = '[{"url": "https://mine.example"}]'
            config = await component.update_build_config(config, PRODUCTS_ID, "scraper")
            assert "mine.example" in config["scraper_inputs"]["value"]
            config = await component.update_build_config(config, "discover_by_keyword", "method")
        assert '"keyword": "mug"' in config["scraper_inputs"]["value"]

    async def test_new_scraper_field_updates_the_help_and_keeps_the_inputs(self) -> None:
        component = _make(BrightDataRunScraperComponent)
        changed = deepcopy(DETAILS)
        changed["scrapers"]["collect_by_url"]["input_schema"].append({"name": "new_field", "type": "text"})
        with _mock_api(_response(json_body=DETAILS), _response(json_body=changed)):
            config = await component.update_build_config(self._config(api_key=API_KEY), PRODUCTS_ID, "scraper")
            config["scraper"]["value"] = PRODUCTS_ID
            config["scraper_inputs"]["value"] = '[{"url": "https://mine.example"}]'
            config = await component.update_build_config(config, PRODUCTS_ID, "scraper")
        assert "mine.example" in config["scraper_inputs"]["value"]
        assert "new_field" in config["scraper_inputs"]["info"]

    async def test_failed_lookup_keeps_the_form(self) -> None:
        component = _make(BrightDataRunScraperComponent)
        config = self._config(api_key=API_KEY)
        with _mock_api(_response(401, text="bad key")):
            assert await component.update_build_config(config, PRODUCTS_ID, "scraper") == self._config(api_key=API_KEY)


@pytest.mark.unit
class TestScraperResults:
    @pytest.mark.parametrize(
        ("response", "status"),
        [
            (_response(202, json_body={"status": "running"}), "running"),
            (_response(json_body={"status": "building"}), "running"),
            (_response(json_body=[{"title": "Mug"}]), "ready"),
        ],
    )
    def test_status(self, response: httpx.Response, status: str) -> None:
        with _mock_api(response):
            result = _make(BrightDataScraperResultsComponent, snapshot_id="sd_1").read_scraper_results()
        assert result.data["status"] == status

    def test_failed_and_unknown_runs_are_errors(self) -> None:
        for response, expected in (
            (_response(json_body={"status": "failed"}), "failed"),
            (_response(404, text="Snapshot does not exist"), "No Bright Data scraper run"),
        ):
            with _mock_api(response):
                result = _make(BrightDataScraperResultsComponent, snapshot_id="sd_1").read_scraper_results()
            assert expected in result.data["error"]

    def test_fields_keep_the_result_short(self) -> None:
        rows = [{"title": "Mug", "price": 9, "variations": ["x"] * 500}, {"title": "Cup"}]
        with _mock_api(_response(json_body=rows)):
            component = _make(BrightDataScraperResultsComponent, snapshot_id="sd_1", fields="title, price,")
            result = component.read_scraper_results()
        assert result.data["records"] == [{"title": "Mug", "price": 9}, {"title": "Cup"}]
        assert result.data["record_count"] == 2
        assert "available_fields" not in result.data

    def test_unknown_field_lists_the_available_ones(self) -> None:
        with _mock_api(_response(json_body=[{"title": "Mug", "final_price": 9}])):
            component = _make(BrightDataScraperResultsComponent, snapshot_id="sd_1", fields="title,price")
            result = component.read_scraper_results()
        assert result.data["records"] == [{"title": "Mug"}]
        assert result.data["unknown_fields"] == ["price"]
        assert result.data["available_fields"] == ["title", "final_price"]

    def test_path_in_snapshot_id_makes_no_request(self) -> None:
        with _mock_api() as request:
            result = _make(BrightDataScraperResultsComponent, snapshot_id="../zone").read_scraper_results()
        request.assert_not_called()
        assert result.data["error"]
