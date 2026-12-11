"""Scrape a web page with Suprsonic and return its content as markdown or HTML."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import BoolInput, DropdownInput, FloatInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data

from lfx_bundles.suprsonic.suprsonic_common import (
    API_KEY_INFO,
    DOCUMENTATION_URL,
    SuprsonicAPIError,
    require_http_url,
    suprsonic_request,
)

MODES = ["fast", "standard", "thorough"]
OUTPUTS = ["markdown", "html"]
# A thorough scrape renders the page behind anti-bot proxies and can take over half a minute.
SCRAPE_TIMEOUT_SECONDS = 90.0


class SuprsonicScrapeComponent(Component):
    """Scrape one page through Suprsonic.

    Suprsonic loads the page on its own servers (a direct fetch, a JavaScript-rendered browser, or anti-bot proxies),
    so this component only sends the URL to ``suprsonic.ai``.
    """

    display_name = "Suprsonic Scrape"
    description = "Scrape a web page with Suprsonic and return its content as clean markdown, with title and links."
    documentation = f"{DOCUMENTATION_URL}#scrape"
    icon = "Zap"
    name = "SuprsonicScrape"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Suprsonic API Key",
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
        DropdownInput(
            name="mode",
            display_name="Mode",
            info=(
                "fast: a direct fetch, no JavaScript. standard: a JavaScript-rendered browser. "
                "thorough: anti-bot proxies for sites that block scrapers."
            ),
            options=MODES,
            value="fast",
            tool_mode=True,
        ),
        DropdownInput(
            name="output_format",
            display_name="Output Format",
            info="markdown: the page's text with headings and links. html: the page's cleaned HTML.",
            options=OUTPUTS,
            value="markdown",
            advanced=True,
        ),
        BoolInput(
            name="main_content_only",
            display_name="Main Content Only",
            info="Leave out navigation, headers and footers.",
            value=True,
            advanced=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for Suprsonic to answer.",
            value=SCRAPE_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Page", name="page", method="scrape_page"),
    ]

    def scrape_page(self) -> Data:
        """Return the page content as ``text``, with its title, description and links as data."""
        try:
            url = require_http_url(self.url)
            mode = str(self.mode or "fast").strip().lower()
            if mode not in MODES:
                msg = f"Choose a mode from: {', '.join(MODES)}; got {mode!r}."
                raise SuprsonicAPIError(msg)
            output = str(self.output_format or "markdown").strip().lower()
            if output not in OUTPUTS:
                msg = f"Choose an output format from: {', '.join(OUTPUTS)}; got {output!r}."
                raise SuprsonicAPIError(msg)
            page = suprsonic_request(
                "/v1/scrape",
                api_key=self.api_key,
                timeout=float(self.timeout or SCRAPE_TIMEOUT_SECONDS),
                json={"url": url, "mode": mode, "output": output, "main_content_only": bool(self.main_content_only)},
            )
        except SuprsonicAPIError as exc:
            logger.error(str(exc))
            self.status = str(exc)
            return Data(text=str(exc), data={"error": str(exc)})
        result = Data(
            text=str(page.get("content") or ""),
            data={"url": url, **{name: value for name, value in page.items() if value is not None}},
        )
        self.status = result
        return result
