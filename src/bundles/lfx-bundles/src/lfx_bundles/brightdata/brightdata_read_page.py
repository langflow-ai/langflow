"""Read a web page with Bright Data and return its content."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from lfx.custom.custom_component.component import Component
from lfx.io import DropdownInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data

from lfx_bundles.brightdata.brightdata_common import (
    API_KEY_INFO,
    COUNTRY_INFO,
    DEFAULT_UNLOCKER_ZONE,
    DOCUMENTATION_URL,
    ZONE_INFO,
    BrightDataAPIError,
    country_code,
    require_http_url,
    zone_request,
)
from lfx_bundles.brightdata.brightdata_search import is_google_redirect

if TYPE_CHECKING:
    import httpx

MARKDOWN = "Markdown"
HTML = "HTML"

_TIMEOUT_SECONDS = 120.0
_NOT_FOUND_STATUSES = {"404", "410"}
_FIRST_ERROR_STATUS = 400


def _failure_reason(response: httpx.Response, url: str) -> str:
    """Explain why a response holds no page, or return an empty string when it holds one.

    Bright Data answers 200 also when the site itself fails, and reports the
    site's status and the reason in ``x-brd-*`` headers.
    """
    code = response.headers.get("x-brd-error-code", "")
    message = response.headers.get("x-brd-error", "").strip()
    site_status = response.headers.get("x-brd-status-code", "")
    if code == "dns_failed" or "resolve host" in message.lower():
        return f"The site in {url} does not exist. Check the URL."
    if site_status in _NOT_FOUND_STATUSES:
        return f"{url} was not found ({site_status}). Check the URL."
    content = response.text.strip()
    site_failed = site_status.isdecimal() and int(site_status) >= _FIRST_ERROR_STATUS
    if site_failed or not content or (message and content == message):
        reason = message or (f"the site answered {site_status}" if site_status else "the page came back empty")
        return f"{url} could not be loaded: {reason.rstrip('.')}."
    return ""


class BrightDataReadPageComponent(Component):
    """Read one public page through Bright Data Web Unlocker.

    Bright Data loads the page on its own network, so this component only sends
    the URL to ``ub.api.brightdata.com``.
    """

    display_name = "Bright Data Read Page"
    description = "Read any public web page with Bright Data, including pages that block bots, as markdown or HTML."
    documentation = f"{DOCUMENTATION_URL}/products/web-unlocker/introduction"
    icon = "Brightdata"
    name = "BrightDataReadPage"

    inputs = [
        SecretStrInput(name="api_key", display_name="Bright Data API Key", info=API_KEY_INFO, required=True),
        MessageTextInput(
            name="url",
            display_name="URL",
            info="The http(s) URL of the page to read.",
            required=True,
            tool_mode=True,
        ),
        DropdownInput(
            name="page_format",
            display_name="Format",
            info="Markdown is the easiest to pass to a model.",
            options=[MARKDOWN, HTML],
            value=MARKDOWN,
            advanced=True,
        ),
        MessageTextInput(name="country", display_name="Country", info=COUNTRY_INFO, advanced=True),
        MessageTextInput(
            name="zone",
            display_name="Zone",
            info=ZONE_INFO.format(zone=DEFAULT_UNLOCKER_ZONE),
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Page", name="page", method="read_page"),
    ]

    def _load(self, url: str) -> str:
        """Return the page content, trying once more when the first attempt comes back empty."""
        payload: dict[str, Any] = {"url": url}
        if self.page_format != HTML:
            payload["data_format"] = "markdown"
        country = country_code(self.country)
        if country:
            payload["country"] = country
        reason = ""
        for _ in range(2):
            response = zone_request(
                api_key=self.api_key,
                zone=self.zone,
                default_zone=DEFAULT_UNLOCKER_ZONE,
                serp=False,
                timeout=_TIMEOUT_SECONDS,
                json=payload,
            )
            reason = _failure_reason(response, url)
            if not reason:
                return response.text.strip()
            if "Check the URL" in reason:
                break
        raise BrightDataAPIError(reason)

    def read_page(self) -> Data:
        """Return the page as one ``Data`` with its content as text."""
        try:
            url = require_http_url(self.url)
            if is_google_redirect(url):
                msg = (
                    "This is a Google redirect link, which cannot be read. "
                    "Use a search result whose is_direct_url is true, or search again with Bing."
                )
                raise BrightDataAPIError(msg, 400)
            content = self._load(url)
        except BrightDataAPIError as exc:
            logger.error(str(exc))
            self.status = str(exc)
            return Data(data={"error": str(exc)}, text_key="error")

        page = Data(data={"url": url, "content": content}, text_key="content")
        self.status = page
        return page
