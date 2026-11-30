"""MrScraper Scrape HTML, retaining the existing MrscraperFetchHtml identifier."""

from lfx.custom.custom_component.component import Component
from lfx.io import BoolInput, Output
from lfx.schema.data import Data

from lfx_bundles.mrscraper.mrscraper_common import (
    api_token_input,
    call_sdk,
    cookies_input,
    optional_integer,
    optional_text,
    page_inputs,
    page_kwargs,
    payload,
    require_updated_node,
    screenshot_capture,
    token_cap_input,
    url_input,
)


class MrscraperFetchHtml(Component):
    """Retrieve a page's raw HTML, optionally with a screenshot, through the SDK."""

    display_name: str = "MrScraper Scrape HTML"
    description: str = "Retrieve the raw HTML of a page. Browser rendering is optional."
    name = "MrscraperFetchHtml"
    icon: str = "MrScraper"
    documentation: str = "https://docs.mrscraper.com"

    inputs = [
        api_token_input(),
        url_input(),
        *page_inputs(loading=True),
        BoolInput(
            name="screenshot",
            display_name="Screenshot",
            value=False,
            info=(
                "Capture a screenshot too (forces browser rendering). "
                "Set to true to include a screenshot, or false (default) for none."
            ),
        ),
        token_cap_input(),
        cookies_input(),
    ]

    outputs = [Output(display_name="HTML", name="data", method="fetch")]

    async def fetch(self) -> Data:
        """Return the page HTML; with a screenshot, the API returns html and screenshot."""
        require_updated_node(self, "home_page")
        result = await call_sdk(
            self.api_token,
            "scrape_html",
            url=(self.url or "").strip(),
            **page_kwargs(self, loading=True),
            screenshot=screenshot_capture(value=self.screenshot),
            token_cap=optional_integer(self.token_cap, name="token_cap"),
            cookies=optional_text(self.cookies),
        )
        return Data(data=payload(result, scalar_key="html"))
