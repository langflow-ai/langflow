"""MrScraper component contracts using the installed SDK and mocked HTTP."""

from __future__ import annotations

import builtins
import inspect
import json
import re
from pathlib import Path
from typing import Any
from unittest.mock import patch
from urllib.parse import quote, quote_plus

import httpx
import pytest
from lfx.custom.custom_component.component import Component
from lfx.custom.utils import create_component_template
from lfx.io import DropdownInput, Output, SecretStrInput
from lfx.schema.data import Data
from lfx.template.utils import update_frontend_node_with_template_values
from lfx_bundles import mrscraper as components
from lfx_bundles.mrscraper import mrscraper_common
from lfx_bundles.mrscraper.mrscraper_account import MrscraperAccount
from lfx_bundles.mrscraper.mrscraper_common import (
    NO_SCREENSHOT,
    api_token_input,
    build_client,
    call_sdk,
    page_inputs,
    page_kwargs,
    payload,
    screenshot_capture,
    url_input,
)
from lfx_bundles.mrscraper.mrscraper_fetch_html import MrscraperFetchHtml
from lfx_bundles.mrscraper.mrscraper_get_screenshot import MrscraperGetScreenshot
from lfx_bundles.mrscraper.mrscraper_scrape_brand import MrscraperScrapeBrand
from lfx_bundles.mrscraper.mrscraper_scrape_json import MrscraperScrapeJson
from lfx_bundles.mrscraper.mrscraper_scrape_markdown import MrscraperScrapeMarkdown
from lfx_bundles.mrscraper.mrscraper_web_search import MrscraperWebSearch
from pydantic import SecretStr

MOCK_MR_API_TOKEN = "test-mrscraper-sdk-token-placeholder"  # noqa: S105
URL = "https://example.com/page"
COOKIES = "cookie_name=value"
TOKEN_CAP = "20"  # noqa: S105
DEFAULT_PROMPT = "Extract all data as complete as possible."
# (component class, output method, SDK method, required values)
COMPONENTS = [
    (MrscraperAccount, "get_account", "status", {}),
    (MrscraperFetchHtml, "fetch", "scrape_html", {"url": URL}),
    (MrscraperScrapeMarkdown, "scrape", "scrape_markdown", {"url": URL}),
    (MrscraperGetScreenshot, "capture", "get_screenshot", {"url": URL}),
    (MrscraperScrapeBrand, "extract_brand", "scrape_brand", {"url": URL}),
    (MrscraperScrapeJson, "extract", "scrape_json", {"url": URL}),
    (MrscraperWebSearch, "search", "web_search", {"query": "running shoes"}),
]
# Placeholders that keep the components retired in 1.13.0 discoverable for saved flows.
RETIRED = {
    "MrscraperAiScraper",
    "MrscraperBatchScrape",
    "MrscraperCrawlWebsite",
    "MrscraperGetResult",
    "MrscraperGetResults",
    "MrscraperRunAiScraper",
    "MrscraperRunManualScraper",
}
PAGE_DEFAULTS = {"timeout": "300", "saveResult": "true", "maxAge": "0"}
LOADING_DEFAULTS = {"warmStart": "false", "blockResources": "false"}
# The MrScraper Standard Service Reference texts, word for word.
STANDARD_TEXTS = {
    "api_token": "API key used to authenticate the request.",
    "url": "Absolute HTTP or HTTPS URL of the page to process.",
    "prompt": (
        "Describe the data shape you want back (e.g. fields like title, price, rating). "
        "This prompt only parses the scraped content. It cannot instruct the scraper flow itself."
    ),
    "html": "Whether to include the page HTML in the response.",
    "browser_rendering": (
        "Whether to load the page in a browser: true enables it, false disables it unless required. "
        "Omit to try without a browser first and switch automatically if blocked. waitForSelector forces true."
    ),
    "timeout": (
        "Maximum seconds to wait for the page to fully load before the request times out. "
        "Increase for slow or complex pages."
    ),
    "warm_start": "Warm up session before going directly to the target URL.",
    "block_resources": (
        "Block images, fonts, and stylesheets from loading. Speeds up scraping and reduces bandwidth usage."
    ),
    "wait_for_selector": (
        "Pause until a specific CSS selector or text appears on the page. Useful for content that loads "
        "asynchronously after the initial page load. Requires a rendered page. Setting this parameter "
        "automatically forces browserRendering to true."
    ),
    "geo_code": "Two-letter country code to load the page from, sent in lowercase.",
    "max_age": (
        "Return a cached result of the same request when it is newer than the selected age. Set to 0 to always "
        "fetch fresh results. A cached result costs the same tokens as the original scrape."
    ),
    "max_retries": "Maximum number of retries, as a non-negative integer. Omit this parameter for no limit.",
    "token_cap": (
        "Maximum total tokens the scrape and its retries can use. Automatic retries are bounded by this cap, "
        "so the total tokens for a single run stay at or below the value you set. Omit for no limit."
    ),
    "cookies": (
        "Cookies to send to the target site, as name=value pairs separated by semicolons (URL-encoded), for "
        "pages behind a login session. The gateway sends them as the Cookie header and never forwards the "
        "parameter itself. A standard Cookie request header works too; this parameter wins when both are sent. "
        "Requests with cookies skip the result cache."
    ),
    "query": "Search query text, trimmed before sending, containing 1 to 1000 characters.",
    "country": "Two-letter country code to search from, sent in lowercase.",
    "num_results": "Number of search results to request, as an integer from 10 to 100. Fewer results may be returned.",
}
SCREENSHOT_TEXTS = {
    MrscraperFetchHtml: (
        "Capture a screenshot too (forces browser rendering). "
        "Set to true to include a screenshot, or false (default) for none."
    ),
    MrscraperGetScreenshot: (
        "full (default) captures the entire scroll height, top captures the first viewport, or a custom size "
        "WIDTHxHEIGHT with optional -ZOOM, e.g. 1280x800 or 1920x1080-75. Width/height 100 to 3840, zoom 25 to 300."
    ),
    MrscraperScrapeJson: "Whether to include a base64 screenshot in the response.",
}
PAGE_INPUTS = ["timeout", "wait_for_selector", "geo_code", "max_age", "max_retries"]
LOADING_INPUTS = [
    "browser_rendering",
    "timeout",
    "warm_start",
    "block_resources",
    "wait_for_selector",
    "geo_code",
    "max_age",
    "max_retries",
]
# Inputs in the order of the reference parameter tables.
INPUT_ORDER = {
    MrscraperAccount: ["api_token"],
    MrscraperFetchHtml: ["api_token", "url", *LOADING_INPUTS, "screenshot", "token_cap", "cookies"],
    MrscraperScrapeMarkdown: ["api_token", "url", *LOADING_INPUTS, "token_cap", "cookies"],
    MrscraperGetScreenshot: ["api_token", "url", "screenshot", *PAGE_INPUTS, "token_cap", "cookies"],
    MrscraperScrapeBrand: ["api_token", "url"],
    MrscraperScrapeJson: ["api_token", "url", "prompt", "html", *LOADING_INPUTS, "screenshot", "token_cap"],
    MrscraperWebSearch: ["api_token", "query", "country", "num_results"],
}
DESCRIPTIONS = {
    MrscraperFetchHtml: "Retrieve the raw HTML of a page. Browser rendering is optional.",
    MrscraperScrapeMarkdown: "Retrieve a page as clean Markdown. Browser rendering is optional.",
    MrscraperGetScreenshot: (
        "Capture a base64 PNG screenshot of the full page, the first viewport, or a custom viewport. "
        "Browser rendering is always enabled."
    ),
    MrscraperScrapeBrand: "Extract a website's colors, typography, logos, and social links as JSON.",
    MrscraperScrapeJson: "Extract structured JSON from a page using a natural-language prompt.",
    MrscraperWebSearch: "Search the web and return ranked results with titles, URLs, descriptions, and sources.",
}


def real_sdk():
    """Skip transport/signature tests only when the optional SDK is absent."""
    import mrscraper

    if getattr(mrscraper, "__lfx_test_stub__", False):
        pytest.skip("mrscraper-sdk is not installed")
    return mrscraper


@pytest.fixture
def http_transport(monkeypatch):
    """Use the real SDK with a local transport; never send provider requests."""
    sdk = real_sdk()
    requests = []
    responses = []

    async def handler(request):
        requests.append(request)
        response = responses.pop(0) if responses else httpx.Response(200, json={"ok": True})
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(
        sdk.MrScraper, "_client", lambda _self: httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    return requests, responses


class RecordingClient:
    """Stand-in SDK client that records which method was called with which keywords."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def __getattr__(self, method: str):
        async def call(**kwargs: Any) -> dict[str, Any]:
            self.calls.append((method, kwargs))
            return {"status_code": 200, "data": {"ok": True}, "headers": {}}

        return call


@pytest.fixture
def recording_client(monkeypatch):
    client = RecordingClient()
    monkeypatch.setattr(mrscraper_common, "build_client", lambda _token: client)
    return client


@pytest.fixture
def recording_client_factory(monkeypatch):
    """Switch to a recording SDK client part-way through a test."""

    def install() -> RecordingClient:
        client = RecordingClient()
        monkeypatch.setattr(mrscraper_common, "build_client", lambda _token: client)
        return client

    return install


def configure(component_class: type[Component], **values: Any) -> Component:
    """Instantiate real Langflow inputs and defaults before executing a component."""
    component = component_class()
    component.set(api_token=MOCK_MR_API_TOKEN, **values)
    return component


def query(request: httpx.Request) -> dict[str, str]:
    return dict(request.url.params)


def raw_query(request: httpx.Request) -> str:
    return request.url.query.decode()


class SavedScrapeHtml(Component):
    """Scrape HTML code saved while Screenshot was a capture choice, run against the current helpers."""

    display_name: str = "MrScraper Scrape HTML"
    name = "MrscraperFetchHtml"

    inputs = [
        api_token_input(),
        url_input(),
        DropdownInput(
            name="screenshot",
            display_name="Screenshot",
            options=[NO_SCREENSHOT, "full", "top"],
            value=NO_SCREENSHOT,
            combobox=True,
        ),
        *page_inputs(loading=True),
    ]

    outputs = [Output(display_name="HTML", name="data", method="fetch")]

    async def fetch(self) -> Data:
        result = await call_sdk(
            self.api_token,
            "scrape_html",
            url=(self.url or "").strip(),
            **page_kwargs(self, loading=True),
            screenshot=screenshot_capture(value=self.screenshot),
        )
        return Data(data=payload(result, scalar_key="html"))


@pytest.mark.unit
def test_services_and_retired_placeholders_are_exported_and_discoverable():
    """Lazy exports and folder discovery expose the seven services and the retired placeholders."""
    from lfx.base.mrscraper import retired
    from lfx.extension.loader._detection import collect_component_classes
    from lfx.extension.loader._discovery import import_bundle_module, iter_bundle_python_files

    expected = {component_class.__name__ for component_class, *_ in COMPONENTS}
    assert set(components.__all__) == expected | RETIRED
    bundle = Path(components.__file__).parent
    discovered = set()
    for path in iter_bundle_python_files(bundle):
        module_name = f"lfx_bundles.mrscraper.{path.stem}"
        module, error, _cause = import_bundle_module(module_name, path)
        assert error is None
        discovered.update(item.__name__ for item in collect_component_classes(module))
    assert discovered == expected | RETIRED
    for name in RETIRED:
        assert issubclass(getattr(components, name), getattr(retired, name))
        assert getattr(components, name).legacy is True
    # Saved flows keep resolving the retained identifiers.
    assert MrscraperAccount.name == "MrscraperAccount"
    assert MrscraperFetchHtml.name == "MrscraperFetchHtml"
    assert MrscraperWebSearch.name == "MrscraperWebSearch"
    assert {getattr(components, name).display_name for name in expected} == {
        "MrScraper Status",
        "MrScraper Scrape HTML",
        "MrScraper Scrape Markdown",
        "MrScraper Get Screenshot",
        "MrScraper Scrape Brand",
        "MrScraper Scrape JSON",
        "MrScraper Web Search",
    }
    assert all(output.name == "data" for name in expected for output in getattr(components, name).outputs)


@pytest.mark.unit
@pytest.mark.parametrize("component_class", [component_class for component_class, *_ in COMPONENTS])
def test_no_component_has_an_action_input(component_class):
    """Action is not an input on any component; only Brand and Search send a fixed action."""
    assert "action" not in {component_input.name for component_input in component_class.inputs}


@pytest.mark.unit
@pytest.mark.parametrize("component_class", list(INPUT_ORDER))
def test_inputs_follow_the_standard_order_and_texts(component_class):
    """Each component lists the reference parameters in table order with the standard descriptions."""
    assert [component_input.name for component_input in component_class.inputs] == INPUT_ORDER[component_class]
    for component_input in component_class.inputs:
        if component_input.name == "screenshot":
            assert component_input.info == SCREENSHOT_TEXTS[component_class]
        else:
            assert component_input.info == STANDARD_TEXTS[component_input.name]
    if component_class in DESCRIPTIONS:
        assert component_class.description == DESCRIPTIONS[component_class]


@pytest.mark.unit
def test_new_inputs_are_optional_advanced_text_fields():
    """Token Cap and Cookies start blank in the advanced settings; Screenshot is a switch that starts off.

    Cookies holds session credentials, so it is a literal password field: Langflow masks it in the editor
    and clears it when a flow is exported.
    """
    for component_class in (MrscraperFetchHtml, MrscraperScrapeMarkdown, MrscraperGetScreenshot, MrscraperScrapeJson):
        token_cap = next(i for i in component_class.inputs if i.name == "token_cap")
        assert (token_cap.display_name, token_cap.value, token_cap.advanced, token_cap.required) == (
            "Token Cap",
            "",
            True,
            False,
        )
    for component_class in (MrscraperFetchHtml, MrscraperScrapeMarkdown, MrscraperGetScreenshot):
        cookies = next(i for i in component_class.inputs if i.name == "cookies")
        assert isinstance(cookies, SecretStrInput)
        assert (cookies.display_name, cookies.value, cookies.advanced, cookies.required) == (
            "Cookies",
            "",
            True,
            False,
        )
        assert (cookies.password, cookies.load_from_db) == (True, False)
        field = create_component_template(component_extractor=component_class())[0]["template"]["cookies"]
        assert (field["_input_type"], field["type"], field["password"], field["load_from_db"]) == (
            "SecretStrInput",
            "str",
            True,
            False,
        )
    screenshot = next(i for i in MrscraperFetchHtml.inputs if i.name == "screenshot")
    template, _ = create_component_template(component_extractor=MrscraperFetchHtml())
    assert (screenshot.value, screenshot.advanced) == (False, False)
    assert template["template"]["screenshot"]["type"] == "bool"


@pytest.mark.unit
@pytest.mark.parametrize(("component_class", "method_name", "_sdk_method", "values"), COMPONENTS)
@pytest.mark.asyncio
async def test_missing_sdk_error(component_class, method_name, _sdk_method, values):
    """Lazy imports retain a useful installation error in minimal environments."""
    original_import = builtins.__import__

    def import_without_mrscraper(name, *args, **kwargs):
        if name == "mrscraper":
            msg = "No module named 'mrscraper'"
            raise ImportError(msg)
        return original_import(name, *args, **kwargs)

    with (
        patch("builtins.__import__", side_effect=import_without_mrscraper),
        pytest.raises(ImportError, match=r"mrscraper-sdk>=0\.14\.0,<0\.15\.0"),
    ):
        await getattr(configure(component_class, **values), method_name)()


@pytest.mark.unit
@pytest.mark.parametrize(("component_class", "method_name", "sdk_method", "values"), COMPONENTS)
@pytest.mark.asyncio
async def test_default_inputs_send_exact_sdk_keywords(
    recording_client, component_class, method_name, sdk_method, values
):
    """Default inputs pass every documented keyword; blank optional fields stay None."""
    await getattr(configure(component_class, **values), method_name)()
    page = {"timeout": 300, "wait_for_selector": None, "geo_code": None, "max_age": 0, "max_retries": None}
    loading = {"browser_rendering": None, "warm_start": False, "block_resources": False}
    limits = {"token_cap": None, "cookies": None}
    expected = {
        "status": {},
        "scrape_html": {"url": URL, **loading, **page, "screenshot": False, **limits},
        "scrape_markdown": {"url": URL, **loading, **page, **limits},
        "get_screenshot": {"url": URL, "screenshot": "full", **page, **limits},
        "scrape_brand": {"url": URL},
        "scrape_json": {
            "url": URL,
            "prompt": DEFAULT_PROMPT,
            "html": True,
            **loading,
            **page,
            "screenshot": False,
            "token_cap": None,
        },
        "web_search": {"query": "running shoes", "country": None, "num_results": 10},
    }[sdk_method]
    assert recording_client.calls == [(sdk_method, expected)]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_status_exposes_only_public_account_fields(http_transport):
    """Status keeps usage and subscription fields and excludes credentials and billing identifiers."""
    requests, responses = http_transport
    response = {
        "message": f"Account found for {MOCK_MR_API_TOKEN}",
        "data": {
            "tokenLimit": 100,
            "tokenUsage": 25,
            "stripeStatus": "active",
            "stripeCustomerId": "private-billing",
            "user": {"email": "u@x.io", "latestApiToken": MOCK_MR_API_TOKEN},
            "subscriptionItem": {
                "name": f"Plan {MOCK_MR_API_TOKEN}",
                "tokenLimit": 100,
                "secret": MOCK_MR_API_TOKEN,
            },
            "scraperAllowance": {
                "remaining": 75,
                "plans": [{"remaining": 75, "api_key": MOCK_MR_API_TOKEN}],
            },
            "rateLimit": {"secret": MOCK_MR_API_TOKEN},
        },
    }
    responses.append(httpx.Response(200, json=response))
    output = await configure(MrscraperAccount).get_account()
    request = requests[0]
    assert request.method == "GET"
    assert str(request.url) == "https://api.app.mrscraper.com/api/v1/subscription-accounts"
    assert request.headers["x-api-token"] == MOCK_MR_API_TOKEN
    assert output.data == {
        "data": {
            "tokenLimit": 100,
            "tokenUsage": 25,
            "stripeStatus": "active",
            "subscriptionItem": {"name": "Plan [REDACTED]", "tokenLimit": 100},
            "scraperAllowance": {"remaining": 75, "plans": [{"remaining": 75}]},
        }
    }


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "kwargs", "label"),
    [
        ("account", {"timeout": 30}, "Account"),
        ("scraper_api", {"url": URL, "html": True}, "Scraper API"),
        ("web_search", {"url": "running shoes", "raw": True}, "Web Search"),
    ],
)
async def test_saved_sdk_calls_require_an_editor_update(http_transport, method, kwargs, label):
    requests, _responses = http_transport
    with pytest.raises(
        ValueError,
        match=rf"Update the MrScraper {label} node in the flow editor .* with MrScraper SDK 0\.14\.",
    ):
        await call_sdk(MOCK_MR_API_TOKEN, method, **kwargs)
    assert not requests


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize(("retry_limit", "capture"), [(0, False), (5, True)])
async def test_updating_a_saved_html_node_keeps_its_request_settings(http_transport, retry_limit, capture):
    """An editor update keeps the saved Screenshot switch, retry limit, token cap, and home-page setting."""
    requests, _responses = http_transport
    current, _ = create_component_template(component_extractor=MrscraperFetchHtml())
    saved = {
        "display_name": "MrScraper Scraper API",
        "template": {
            "code": {"value": "old component source"},
            "max_retries": {"type": "int", "value": retry_limit},
            "screenshot": {"type": "bool", "value": capture},
            "home_page": {"type": "bool", "value": True},
            "token_cap": {"type": "str", "value": "20"},
        },
    }
    template = update_frontend_node_with_template_values(current, saved)["template"]
    assert template["screenshot"]["value"] is capture
    await configure(
        MrscraperFetchHtml,
        url=URL,
        max_retries=template["max_retries"]["value"],
        screenshot=template["screenshot"]["value"],
        warm_start=template["warm_start"]["value"],
        token_cap=template["token_cap"]["value"],
    ).fetch()
    params = query(requests[0])
    assert params["maxRetries"] == str(retry_limit)
    assert params["screenshot"] == ("true" if capture else "false")
    assert params.get("browserRendering") == ("true" if capture else None)
    assert params["warmStart"] == "true"
    assert params["tokenCap"] == "20"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (False, False),
        (True, True),
        (None, False),
        ("", False),
        (" ", False),
        ("None", False),
        ("full", True),
        ("top", True),
        ("1280x800", True),
        (" 1920x1080-75 ", True),
        ("100x3840-300", True),
    ],
)
def test_screenshot_switch_accepts_saved_capture_choices(value, expected):
    """Flows saved with a capture choice keep their meaning: None means no screenshot, an area means one."""
    assert screenshot_capture(value=value) is expected


@pytest.mark.unit
@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("true", True),
        ("false", False),
        ("True", True),
        ("FALSE", False),
        ("1", True),
        ("0", False),
        ("yes", True),
        ("no", False),
        ("Yes", True),
        ("NO", False),
        (" true ", True),
        ("\tno\n", False),
    ],
)
def test_screenshot_switch_accepts_boolean_text(value, expected):
    """The true/false, 1/0, and yes/no text a Langflow switch accepts keeps its meaning, in any case."""
    assert screenshot_capture(value=value) is expected


@pytest.mark.unit
@pytest.mark.parametrize(
    ("value", "sent"),
    [("true", "true"), ("false", "false"), ("1", "true"), ("0", "false"), ("yes", "true"), ("no", "false")],
)
@pytest.mark.asyncio
async def test_scrape_html_screenshot_accepts_switch_text(http_transport, value, sent):
    """Scrape HTML sends the boolean for each text value its Screenshot switch accepts."""
    requests, _responses = http_transport
    await configure(MrscraperFetchHtml, url=URL, screenshot=value).fetch()
    params = query(requests[0])
    assert params["screenshot"] == sent
    assert params.get("browserRendering") == ("true" if sent == "true" else None)


@pytest.mark.unit
@pytest.mark.parametrize("value", ["99x800", "1280x800-301", "1280X800", "fullpage", "yes please", "y", "on"])
def test_screenshot_switch_rejects_other_text(value):
    with pytest.raises(ValueError, match="screenshot must be a boolean"):
        screenshot_capture(value=value)


@pytest.mark.unit
@pytest.mark.parametrize(("capture", "sent"), [(NO_SCREENSHOT, "false"), ("full", "true"), ("1280x800", "true")])
@pytest.mark.asyncio
async def test_code_saved_with_a_capture_choice_keeps_running(http_transport, capture, sent):
    """Scrape HTML code saved with the capture dropdown still sends a valid boolean screenshot."""
    requests, _responses = http_transport
    await configure(SavedScrapeHtml, url=URL, screenshot=capture, browser_rendering="Disabled").fetch()
    params = query(requests[0])
    assert params["screenshot"] == sent
    assert params["browserRendering"] == sent
    assert "tokenCap" not in params
    assert "cookies" not in params


@pytest.mark.unit
@pytest.mark.asyncio
async def test_scrape_html_defaults_and_text_output(http_transport):
    """Scrape HTML sends html=true and the documented defaults; text is boxed as html."""
    requests, responses = http_transport
    responses.append(httpx.Response(200, text="<html>plain</html>", headers={"content-type": "text/html"}))
    output = await configure(MrscraperFetchHtml, url=URL).fetch()
    request = requests[0]
    assert request.method == "GET"
    assert request.url.host == "api.mrscraper.com"
    assert query(request) == {
        "url": URL,
        "html": "true",
        "markdown": "false",
        "timeout": "300",
        **LOADING_DEFAULTS,
        "saveResult": "true",
        "maxAge": "0",
        "screenshot": "false",
    }
    assert list(query(request)) == [
        "url",
        "html",
        "markdown",
        "timeout",
        "warmStart",
        "blockResources",
        "saveResult",
        "maxAge",
        "screenshot",
    ]
    assert "token" not in query(request)
    assert request.extensions["timeout"]["read"] == 330
    assert output.data == {"html": "<html>plain</html>"}


@pytest.mark.unit
@pytest.mark.asyncio
async def test_scrape_html_maps_every_option(http_transport):
    """Every Scrape HTML input reaches the request, explicit zero is kept, and a screenshot renders."""
    requests, responses = http_transport
    expected = {"html": "<html>page</html>", "screenshot": "base64-image"}
    responses.append(httpx.Response(200, json=expected))
    output = await configure(
        MrscraperFetchHtml,
        url=f"  {URL}\n",
        screenshot=True,
        browser_rendering="Disabled",
        timeout=45,
        warm_start=True,
        block_resources=True,
        wait_for_selector=" .ready ",
        geo_code="ID",
        max_age=86400000,
        max_retries="0",
        token_cap=f" {TOKEN_CAP} ",
        cookies=f"  {COOKIES}\t",
    ).fetch()
    request = requests[0]
    assert list(query(request).items()) == [
        ("url", URL),
        ("html", "true"),
        ("markdown", "false"),
        # A screenshot and a selector need a rendered page, so they override Disabled.
        ("browserRendering", "true"),
        ("timeout", "45"),
        ("warmStart", "true"),
        ("blockResources", "true"),
        ("waitForSelector", ".ready"),
        ("geoCode", "id"),
        # Results are always saved; the token cap follows saveResult.
        ("saveResult", "true"),
        ("tokenCap", "20"),
        ("maxAge", "86400000"),
        ("maxRetries", "0"),
        ("screenshot", "true"),
        ("cookies", COOKIES),
    ]
    assert raw_query(request).endswith("&screenshot=true&cookies=cookie_name%3Dvalue")
    assert request.extensions["timeout"]["read"] == 75
    assert output.data == expected


@pytest.mark.unit
@pytest.mark.parametrize("rendering", ["Auto", "Enabled", "Disabled"])
@pytest.mark.asyncio
async def test_scrape_html_screenshot_always_sends_browser_rendering(http_transport, rendering):
    """A screenshot sends browserRendering=true, whatever the rendering choice."""
    requests, _responses = http_transport
    await configure(MrscraperFetchHtml, url=URL, screenshot=True, browser_rendering=rendering).fetch()
    assert query(requests[0])["browserRendering"] == "true"
    assert query(requests[0])["screenshot"] == "true"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("component_class", "method_name"),
    [(MrscraperFetchHtml, "fetch"), (MrscraperScrapeMarkdown, "scrape"), (MrscraperScrapeJson, "extract")],
)
@pytest.mark.parametrize("rendering", ["Auto", "Disabled"])
@pytest.mark.asyncio
async def test_wait_for_selector_forces_browser_rendering(http_transport, component_class, method_name, rendering):
    """A selector needs a rendered page, so it sends browserRendering=true even when Disabled is chosen."""
    requests, _responses = http_transport
    component = configure(component_class, url=URL, browser_rendering=rendering, wait_for_selector="body")
    await getattr(component, method_name)()
    assert query(requests[0])["browserRendering"] == "true"
    assert query(requests[0])["waitForSelector"] == "body"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("component_class", "method_name"),
    [(MrscraperFetchHtml, "fetch"), (MrscraperScrapeMarkdown, "scrape"), (MrscraperScrapeJson, "extract")],
)
@pytest.mark.parametrize(("rendering", "sent"), [("Auto", None), ("Enabled", "true"), ("Disabled", "false")])
@pytest.mark.asyncio
async def test_browser_rendering_choices(http_transport, component_class, method_name, rendering, sent):
    """Auto omits browserRendering; Enabled and Disabled send true and false."""
    requests, _responses = http_transport
    await getattr(configure(component_class, url=URL, browser_rendering=rendering), method_name)()
    assert query(requests[0]).get("browserRendering") == sent


@pytest.mark.unit
@pytest.mark.asyncio
async def test_scrape_markdown_defaults_options_and_text_output(http_transport):
    """Scrape Markdown sends markdown=true; text is boxed as markdown."""
    requests, responses = http_transport
    responses.append(httpx.Response(200, text="# Page", headers={"content-type": "text/markdown"}))
    responses.append(httpx.Response(200, text="# Page", headers={"content-type": "text/markdown"}))
    output = await configure(MrscraperScrapeMarkdown, url=URL).scrape()
    await configure(
        MrscraperScrapeMarkdown,
        url=URL,
        browser_rendering="Disabled",
        block_resources=True,
        geo_code="gb",
        max_retries="1",
        token_cap=TOKEN_CAP,
        cookies=COOKIES,
    ).scrape()
    assert list(query(requests[0]).items()) == [
        ("url", URL),
        ("markdown", "true"),
        ("html", "false"),
        ("screenshot", "false"),
        ("timeout", "300"),
        ("warmStart", "false"),
        ("blockResources", "false"),
        ("saveResult", "true"),
        ("maxAge", "0"),
    ]
    assert list(query(requests[1]).items()) == [
        ("url", URL),
        ("markdown", "true"),
        ("html", "false"),
        ("screenshot", "false"),
        ("browserRendering", "false"),
        ("timeout", "300"),
        ("warmStart", "false"),
        ("blockResources", "true"),
        ("geoCode", "gb"),
        ("saveResult", "true"),
        ("tokenCap", "20"),
        ("maxAge", "0"),
        ("maxRetries", "1"),
        ("cookies", COOKIES),
    ]
    assert output.data == {"markdown": "# Page"}


@pytest.mark.unit
@pytest.mark.parametrize("area", [None, "full", "top", "1280x800", "1920x1080-75"])
@pytest.mark.asyncio
async def test_get_screenshot_sends_the_area_and_fixed_fields(http_transport, recording_client_factory, area):
    """Get Screenshot sends the chosen area (full by default) with html=false, markdown=false, and rendering."""
    requests, responses = http_transport
    expected = {"html": "<html>page</html>", "screenshot": "base64-image"}
    responses.append(httpx.Response(200, json=expected))
    values = {"url": URL} if area is None else {"url": URL, "screenshot": area}
    output = await configure(MrscraperGetScreenshot, **values).capture()
    assert list(query(requests[0]).items()) == [
        ("url", URL),
        ("screenshot", area or "full"),
        ("html", "false"),
        ("markdown", "false"),
        ("browserRendering", "true"),
        ("timeout", "300"),
        ("saveResult", "true"),
        ("maxAge", "0"),
    ]
    assert output.data == expected
    client = recording_client_factory()
    await configure(MrscraperGetScreenshot, **values).capture()
    assert client.calls == [
        (
            "get_screenshot",
            {
                "url": URL,
                "screenshot": area or "full",
                "timeout": 300,
                "wait_for_selector": None,
                "geo_code": None,
                "max_age": 0,
                "max_retries": None,
                "token_cap": None,
                "cookies": None,
            },
        )
    ]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_get_screenshot_maps_the_page_options(http_transport):
    """Get Screenshot passes its page options in the standard order after the fixed fields."""
    requests, _responses = http_transport
    await configure(
        MrscraperGetScreenshot,
        url=URL,
        screenshot="top",
        timeout=120,
        wait_for_selector="#results",
        geo_code="DE",
        max_retries="2",
        token_cap=TOKEN_CAP,
        cookies=COOKIES,
    ).capture()
    assert list(query(requests[0]).items()) == [
        ("url", URL),
        ("screenshot", "top"),
        ("html", "false"),
        ("markdown", "false"),
        ("browserRendering", "true"),
        ("timeout", "120"),
        ("waitForSelector", "#results"),
        ("geoCode", "de"),
        ("saveResult", "true"),
        ("tokenCap", "20"),
        ("maxAge", "0"),
        ("maxRetries", "2"),
        ("cookies", COOKIES),
    ]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("component_class", "method_name", "values", "expected"),
    [
        (
            MrscraperFetchHtml,
            "fetch",
            {
                "url": "https://example.com",
                "browser_rendering": "Enabled",
                "warm_start": True,
                "wait_for_selector": "body",
                "timeout": 120,
                "token_cap": "20",
                "cookies": COOKIES,
            },
            "url=https%3A%2F%2Fexample.com&html=true&markdown=false&browserRendering=true&timeout=120"
            "&warmStart=true&blockResources=false&waitForSelector=body&saveResult=true&tokenCap=20&maxAge=0"
            "&screenshot=false&cookies=cookie_name%3Dvalue",
        ),
        (
            MrscraperScrapeMarkdown,
            "scrape",
            {
                "url": "https://example.com",
                "warm_start": True,
                "max_age": 86400000,
                "token_cap": "20",
                "cookies": COOKIES,
            },
            "url=https%3A%2F%2Fexample.com&markdown=true&html=false&screenshot=false&timeout=300&warmStart=true"
            "&blockResources=false&saveResult=true&tokenCap=20&maxAge=86400000&cookies=cookie_name%3Dvalue",
        ),
        (
            MrscraperGetScreenshot,
            "capture",
            {"url": "https://example.com", "screenshot": "top", "timeout": 120, "token_cap": "20", "cookies": COOKIES},
            "url=https%3A%2F%2Fexample.com&screenshot=top&html=false&markdown=false&browserRendering=true"
            "&timeout=120&saveResult=true&tokenCap=20&maxAge=0&cookies=cookie_name%3Dvalue",
        ),
        (
            MrscraperScrapeJson,
            "extract",
            {
                "url": "https://example.com",
                "prompt": "Extract the title",
                "browser_rendering": "Enabled",
                "token_cap": "20",
            },
            "url=https%3A%2F%2Fexample.com&prompt=Extract+the+title&agent=general&html=true&browserRendering=true"
            "&timeout=300&warmStart=false&blockResources=false&saveResult=true&tokenCap=20&maxAge=0"
            "&screenshot=false",
        ),
    ],
)
@pytest.mark.asyncio
async def test_reference_example_requests(http_transport, component_class, method_name, values, expected):
    """The reference example inputs produce the reference queries byte for byte."""
    requests, _responses = http_transport
    await getattr(configure(component_class, **values), method_name)()
    assert requests[0].method == "GET"
    assert raw_query(requests[0]) == expected


@pytest.mark.unit
@pytest.mark.parametrize(
    ("component_class", "method_name"),
    [(MrscraperFetchHtml, "fetch"), (MrscraperScrapeMarkdown, "scrape"), (MrscraperGetScreenshot, "capture")],
)
@pytest.mark.asyncio
async def test_blank_token_cap_and_cookies_are_left_out(http_transport, component_class, method_name):
    """Blank Token Cap and Cookies fields are unset, so the request omits them."""
    requests, _responses = http_transport
    await getattr(configure(component_class, url=URL, token_cap="  ", cookies=" \n "), method_name)()  # noqa: S106
    assert not {"tokenCap", "cookies"} & set(query(requests[0]))


@pytest.mark.unit
@pytest.mark.parametrize(
    ("component_class", "method_name"),
    [(MrscraperFetchHtml, "fetch"), (MrscraperScrapeMarkdown, "scrape"), (MrscraperGetScreenshot, "capture")],
)
@pytest.mark.asyncio
async def test_cookies_from_a_secret_value_are_sent_as_text(http_transport, component_class, method_name):
    """A Cookies value that arrives as a secret, as credential variables do, is sent trimmed and last."""
    requests, _responses = http_transport
    await getattr(configure(component_class, url=URL, cookies=SecretStr(f" {COOKIES}\n")), method_name)()
    assert raw_query(requests[0]).endswith("&cookies=cookie_name%3Dvalue")


@pytest.mark.unit
@pytest.mark.asyncio
async def test_scrape_brand_sends_only_the_url_and_fixed_fields(http_transport):
    """Scrape Brand takes only the URL; the SDK adds action and bundle and waits 120 seconds."""
    requests, responses = http_transport
    brand = {"data": {"job_id": "job-1", "status": "succeeded", "brand": {"colors": {}}}, "message": "ok"}
    responses.append(httpx.Response(200, json=brand))
    output = await configure(MrscraperScrapeBrand, url=f" {URL}\n").extract_brand()
    assert {i.name for i in MrscraperScrapeBrand.inputs} == {"api_token", "url"}
    assert list(query(requests[0]).items()) == [("action", "brand-scraping"), ("url", URL), ("bundle", "none")]
    assert requests[0].extensions["timeout"]["read"] == 120
    assert output.data == brand


@pytest.mark.unit
@pytest.mark.asyncio
async def test_scrape_json_defaults_options_and_post_fallback(http_transport):
    """Scrape JSON uses GET with agent=general and switches to POST for long prompts."""
    requests, responses = http_transport
    result = {"success": True, "data": {"title": "Example"}, "html": "<html></html>"}
    responses.extend([httpx.Response(200, json=result) for _ in range(3)])
    output = await configure(MrscraperScrapeJson, url=URL).extract()
    await configure(
        MrscraperScrapeJson,
        url=URL,
        prompt="Extract the title",
        html=False,
        screenshot=True,
        warm_start=True,
        token_cap=TOKEN_CAP,
    ).extract()
    long_prompt = "Extract every field. Json Schema: " + "x" * 8000
    await configure(MrscraperScrapeJson, url=URL, prompt=long_prompt, token_cap=TOKEN_CAP).extract()
    assert "cookies" not in {i.name for i in MrscraperScrapeJson.inputs}
    assert requests[0].method == "GET"
    assert query(requests[0]) == {
        "url": URL,
        "prompt": DEFAULT_PROMPT,
        "agent": "general",
        "html": "true",
        "timeout": "300",
        **LOADING_DEFAULTS,
        "saveResult": "true",
        "maxAge": "0",
        "screenshot": "false",
    }
    # Including a screenshot does not choose browser rendering, so Auto still omits it.
    assert list(query(requests[1]).items()) == [
        ("url", URL),
        ("prompt", "Extract the title"),
        ("agent", "general"),
        ("html", "false"),
        ("timeout", "300"),
        ("warmStart", "true"),
        ("blockResources", "false"),
        ("saveResult", "true"),
        ("tokenCap", "20"),
        ("maxAge", "0"),
        ("screenshot", "true"),
    ]
    assert requests[2].method == "POST"
    assert json.loads(requests[2].content) == {"url": URL, "prompt": long_prompt, "agent": "general"}
    assert list(query(requests[2]).items()) == [
        ("html", "true"),
        ("timeout", "300"),
        ("warmStart", "false"),
        ("blockResources", "false"),
        ("saveResult", "true"),
        ("tokenCap", "20"),
        ("maxAge", "0"),
        ("screenshot", "false"),
    ]
    assert output.data == result


@pytest.mark.unit
@pytest.mark.asyncio
async def test_web_search_sends_country_only_when_set(http_transport):
    """Web Search sends action=websearch, trims the query, and omits a blank country."""
    requests, responses = http_transport
    results = {"success": True, "data": [{"rank": 1, "title": "Example"}]}
    responses.extend([httpx.Response(200, json=results), httpx.Response(200, json=results)])
    output = await configure(MrscraperWebSearch, query=" running shoes ").search()
    await configure(MrscraperWebSearch, query="running shoes", country="ID", num_results=20).search()
    assert list(query(requests[0]).items()) == [
        ("action", "websearch"),
        ("query", "running shoes"),
        ("numResults", "10"),
    ]
    assert query(requests[1]) == {"action": "websearch", "query": "running shoes", "country": "id", "numResults": "20"}
    assert requests[0].extensions["timeout"]["read"] == 120
    assert output.data == results


@pytest.mark.unit
@pytest.mark.parametrize(
    ("component_class", "method_name", "values", "message"),
    [
        (MrscraperFetchHtml, "fetch", {"url": "example.com"}, "url"),
        (MrscraperFetchHtml, "fetch", {"url": URL, "timeout": 0}, "timeout"),
        (MrscraperFetchHtml, "fetch", {"url": URL, "timeout": 331}, "timeout"),
        (MrscraperFetchHtml, "fetch", {"url": URL, "max_age": -1}, "max_age"),
        (MrscraperFetchHtml, "fetch", {"url": URL, "max_age": 604800001}, "max_age"),
        (MrscraperFetchHtml, "fetch", {"url": URL, "max_retries": "-1"}, "max_retries"),
        (MrscraperFetchHtml, "fetch", {"url": URL, "max_retries": "1.5"}, "max_retries"),
        (MrscraperFetchHtml, "fetch", {"url": URL, "geo_code": "usa"}, "geo_code"),
        (MrscraperFetchHtml, "fetch", {"url": URL, "wait_for_selector": "a" * 501}, "wait_for_selector"),
        (MrscraperFetchHtml, "fetch", {"url": URL, "browser_rendering": "Sometimes"}, "browser_rendering"),
        (MrscraperFetchHtml, "fetch", {"url": URL, "token_cap": "0"}, "token_cap"),
        (MrscraperFetchHtml, "fetch", {"url": URL, "token_cap": "-1"}, "token_cap"),
        (MrscraperFetchHtml, "fetch", {"url": URL, "token_cap": "1.5"}, "token_cap"),
        (MrscraperScrapeMarkdown, "scrape", {"url": URL, "geo_code": "1a"}, "geo_code"),
        (MrscraperScrapeMarkdown, "scrape", {"url": URL, "token_cap": "twenty"}, "token_cap"),
        (MrscraperGetScreenshot, "capture", {"url": URL, "timeout": 331}, "timeout"),
        (MrscraperGetScreenshot, "capture", {"url": URL, "screenshot": "99x800"}, "screenshot"),
        (MrscraperGetScreenshot, "capture", {"url": URL, "screenshot": "None"}, "screenshot"),
        (MrscraperGetScreenshot, "capture", {"url": URL, "token_cap": "0"}, "token_cap"),
        (MrscraperScrapeBrand, "extract_brand", {"url": "example.com"}, "url"),
        (MrscraperScrapeJson, "extract", {"url": URL, "prompt": " "}, "prompt"),
        (MrscraperScrapeJson, "extract", {"url": URL, "token_cap": "0"}, "token_cap"),
        (MrscraperWebSearch, "search", {"query": " "}, "query"),
        (MrscraperWebSearch, "search", {"query": "test", "num_results": 9}, "num_results"),
        (MrscraperWebSearch, "search", {"query": "test", "num_results": 101}, "num_results"),
        (MrscraperWebSearch, "search", {"query": "test", "country": "usa"}, "country"),
    ],
)
@pytest.mark.asyncio
async def test_invalid_options_fail_before_http(http_transport, component_class, method_name, values, message):
    """Invalid input is rejected before any request rather than silently replaced by a default."""
    requests, _responses = http_transport
    with pytest.raises(ValueError, match=message):
        await getattr(configure(component_class, **values), method_name)()
    assert requests == []


@pytest.mark.unit
@pytest.mark.parametrize("status", [401, 422, 500])
@pytest.mark.asyncio
async def test_api_errors_propagate_without_token(http_transport, status):
    """Provider errors fail the node and keep the token out of the message."""
    sdk = real_sdk()
    _requests, responses = http_transport
    responses.append(httpx.Response(status, json={"message": f"request failed {MOCK_MR_API_TOKEN}"}))
    with pytest.raises(sdk.MrScraperError) as error:
        await configure(MrscraperFetchHtml, url=URL).fetch()
    assert MOCK_MR_API_TOKEN not in str(error.value)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("component_class", "method_name"),
    [(MrscraperFetchHtml, "fetch"), (MrscraperScrapeMarkdown, "scrape"), (MrscraperGetScreenshot, "capture")],
)
@pytest.mark.asyncio
async def test_api_errors_hide_the_cookies(http_transport, component_class, method_name):
    """The request URL in an API error shows the cookies parameter without its value."""
    sdk = real_sdk()
    _requests, responses = http_transport
    responses.append(httpx.Response(500, json={"message": "failed"}))
    with pytest.raises(sdk.APIError) as error:
        await getattr(configure(component_class, url=URL, cookies=COOKIES), method_name)()
    message = str(error.value)
    # The SDK replaces the value in the request URL, with the marker URL-encoded or not.
    assert re.search(r"cookies=(?:\[REDACTED\]|%5BREDACTED%5D)", message)
    assert COOKIES not in message
    assert quote(COOKIES, safe="") not in message
    assert error.value.status_code == 500


@pytest.mark.unit
@pytest.mark.asyncio
async def test_network_timeout_propagates(http_transport):
    """A failed HTTP request is surfaced through the SDK network exception."""
    sdk = real_sdk()
    _requests, responses = http_transport
    responses.append(httpx.ReadTimeout("Timed out"))
    with pytest.raises(sdk.NetworkError, match="Timed out"):
        await configure(MrscraperAccount).get_account()


@pytest.mark.unit
@pytest.mark.parametrize("token", [None, "", "   "])
def test_blank_token_never_uses_environment_credentials(monkeypatch, token):
    """A component must use its configured credential, even when the SDK env var exists."""
    monkeypatch.setenv("MRSCRAPER_API_TOKEN", MOCK_MR_API_TOKEN)
    with pytest.raises(ValueError, match="API token is required"):
        build_client(token)


@pytest.mark.unit
@pytest.mark.parametrize(
    "encoding", ["raw", "quoted", "plus", "json", "quoted_json", "plus_json", "quoted_unicode_json"]
)
@pytest.mark.asyncio
async def test_network_errors_redact_every_token_variant(http_transport, encoding):
    """Redact raw, URL-encoded, and JSON-escaped tokens while preserving the exception kind."""
    sdk = real_sdk()
    _requests, responses = http_transport
    # Header-safe ASCII that still changes under URL and JSON encoding.
    token = 'private token/"value"+x'  # noqa: S105
    transform = {
        "raw": lambda value: value,
        "quoted": lambda value: quote(value, safe=""),
        "plus": quote_plus,
        "json": lambda value: json.dumps(value)[1:-1],
        "quoted_json": lambda value: quote(json.dumps(value)[1:-1], safe=""),
        "plus_json": lambda value: quote_plus(json.dumps(value)[1:-1]),
        "quoted_unicode_json": lambda value: quote(json.dumps(value, ensure_ascii=False)[1:-1], safe=""),
    }[encoding]
    responses.append(httpx.ReadTimeout("Timed out with " + transform(token)))
    with pytest.raises(sdk.NetworkError) as error:
        await call_sdk(token, "scrape_html", url=URL)
    assert error.value.__cause__ is None
    assert error.value.__suppress_context__
    assert "Timed out" in str(error.value)
    assert "[REDACTED]" in str(error.value)
    assert transform(token) not in str(error.value)


@pytest.mark.unit
class TestSdkContract:
    """Check call-site keywords against the real package, independent of HTTP mocks."""

    def test_client_accepts_token_kwarg(self):
        assert "token" in inspect.signature(real_sdk().MrScraper).parameters

    @pytest.mark.parametrize(("component_class", "method_name", "sdk_method", "values"), COMPONENTS)
    @pytest.mark.asyncio
    async def test_components_expose_every_sdk_keyword(
        self, recording_client, component_class, method_name, sdk_method, values
    ):
        """Each component passes exactly the SDK method's documented parameters."""
        await getattr(configure(component_class, **values), method_name)()
        [(called, kwargs)] = recording_client.calls
        assert called == sdk_method
        parameters = set(inspect.signature(getattr(real_sdk().MrScraper, sdk_method)).parameters) - {"self"}
        assert set(kwargs) == parameters
