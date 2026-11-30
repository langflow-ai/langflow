"""MrScraper Get Screenshot."""

from lfx.custom.custom_component.component import Component
from lfx.io import DropdownInput, Output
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
    token_cap_input,
    url_input,
)


class MrscraperGetScreenshot(Component):
    """Capture a screenshot of the full page, the first viewport, or a custom viewport through the SDK."""

    display_name: str = "MrScraper Get Screenshot"
    description: str = (
        "Capture a base64 PNG screenshot of the full page, the first viewport, or a custom viewport. "
        "Browser rendering is always enabled."
    )
    name = "MrscraperGetScreenshot"
    icon: str = "MrScraper"
    documentation: str = "https://docs.mrscraper.com"

    inputs = [
        api_token_input(),
        url_input(),
        DropdownInput(
            name="screenshot",
            display_name="Screenshot",
            options=["full", "top"],
            value="full",
            combobox=True,
            info=(
                "full (default) captures the entire scroll height, top captures the first viewport, "
                "or a custom size WIDTHxHEIGHT with optional -ZOOM, e.g. 1280x800 or 1920x1080-75. "
                "Width/height 100 to 3840, zoom 25 to 300."
            ),
        ),
        *page_inputs(loading=False),
        token_cap_input(),
        cookies_input(),
    ]

    outputs = [Output(display_name="Screenshot", name="data", method="capture")]

    async def capture(self) -> Data:
        """Return the screenshot and page HTML; the SDK sends html=false, markdown=false, and browserRendering=true."""
        result = await call_sdk(
            self.api_token,
            "get_screenshot",
            url=(self.url or "").strip(),
            screenshot=optional_text(self.screenshot) or "full",
            **page_kwargs(self, loading=False),
            token_cap=optional_integer(self.token_cap, name="token_cap"),
            cookies=optional_text(self.cookies),
        )
        return Data(data=payload(result, scalar_key="screenshot"))
