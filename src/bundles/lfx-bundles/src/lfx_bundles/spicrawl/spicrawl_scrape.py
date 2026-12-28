"""Scrape a web page with Spicrawl and return its content as markdown."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import BoolInput, FloatInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data

from lfx_bundles.spicrawl.spicrawl_common import (
    API_KEY_INFO,
    DOCUMENTATION_URL,
    SpicrawlAPIError,
    require_http_url,
    spicrawl_request,
)

# A blocked page is retried with stronger rendering on Spicrawl's side, which takes longer.
SCRAPE_TIMEOUT_SECONDS = 120.0


class SpicrawlScrapeComponent(Component):
    """Scrape one page through Spicrawl."""

    display_name = "Spicrawl Scrape"
    description = "Scrape a web page with Spicrawl and return its content as markdown."
    documentation = f"{DOCUMENTATION_URL}/api-reference/scrape/scrape-post"
    icon = "Spicrawl"
    name = "SpicrawlScrape"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Spicrawl API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        MessageTextInput(
            name="url",
            display_name="URL",
            info="The http(s) URL of the page to scrape.",
            required=True,
            tool_mode=True,
        ),
        BoolInput(
            name="render_js",
            display_name="Always Render JavaScript",
            info=(
                "Turn on for pages that build their content with JavaScript. "
                "When off, a browser is used only if the plain fetch fails or is blocked, so such pages can come back "
                "with content missing."
            ),
            value=False,
            advanced=True,
        ),
        BoolInput(
            name="main_content_only",
            display_name="Main Content Only",
            info="Leave out navigation, footers and sidebars.",
            value=True,
            advanced=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for Spicrawl to answer.",
            value=SCRAPE_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Page", name="page", method="scrape_page"),
    ]

    def _error(self, message: str, **fields) -> Data:
        logger.error(message)
        self.status = message
        return Data(data={"text": message, "error": message, **fields})

    def scrape_page(self) -> Data:
        """Return the page as one ``Data`` with the markdown content as ``text``."""
        try:
            url = require_http_url(self.url)
            # The JSON envelope carries the markdown together with the site's own status.
            payload: dict[str, object] = {"url": url, "response_format": "json"}
            if self.render_js:
                payload["js_render"] = True
            if not self.main_content_only:
                payload["main_content_only"] = False
            body = spicrawl_request(
                "POST",
                "/v1/scrape",
                api_key=self.api_key,
                timeout=float(self.timeout or SCRAPE_TIMEOUT_SECONDS),
                json=payload,
            )
        except SpicrawlAPIError as exc:
            return self._error(str(exc))

        status = body.get("status")
        markdown = body.get("content")
        if not isinstance(status, int) or not isinstance(markdown, str):
            return self._error("Spicrawl API returned a scrape response without a status and content.")
        # Spicrawl answers 200 even when the site does not: that body is a block or error page.
        if status >= 400:  # noqa: PLR2004
            message = f"{url} answered HTTP {status}, so there is no page content."
            return self._error(message, url=url, status_code=status, credits=body.get("credits"))

        page = Data(
            data={
                "text": markdown,
                "url": url,
                "final_url": body.get("final_url") or url,
                "status_code": status,
                "markdown": markdown,
                "truncated": bool(body.get("truncated")),
                "credits": body.get("credits"),
                "warnings": body.get("warnings") or [],
            },
        )
        self.status = page
        return page
