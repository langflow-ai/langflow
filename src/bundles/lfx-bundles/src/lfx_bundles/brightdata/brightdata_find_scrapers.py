"""Find ready-made Bright Data scrapers and the inputs they need."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any

from lfx.custom.custom_component.component import Component
from lfx.io import IntInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data

from lfx_bundles.brightdata.brightdata_common import API_KEY_INFO, DOCUMENTATION_URL, BrightDataAPIError
from lfx_bundles.brightdata.brightdata_scraper_api import scraper_methods, search_catalog

MAX_SCRAPERS_LIMIT = 10


class BrightDataFindScrapersComponent(Component):
    """Look up scrapers by site or data type, with everything Run Scraper needs to call them."""

    display_name = "Bright Data Find Scrapers"
    description = (
        "Find ready-made Bright Data scrapers for a site, with the scraper ID, methods and inputs "
        "that Bright Data Run Scraper needs."
    )
    documentation = f"{DOCUMENTATION_URL}/products/scrapers/overview"
    icon = "Brightdata"
    name = "BrightDataFindScrapers"

    inputs = [
        SecretStrInput(name="api_key", display_name="Bright Data API Key", info=API_KEY_INFO, required=True),
        MessageTextInput(
            name="query",
            display_name="Site or Data Type",
            info='What to look for, such as "amazon reviews", "linkedin.com jobs", or a URL from the site.',
            required=True,
            tool_mode=True,
        ),
        IntInput(
            name="max_scrapers",
            display_name="Max Scrapers",
            info=f"The most scrapers to return, from 1 to {MAX_SCRAPERS_LIMIT}.",
            value=5,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Scrapers", name="scrapers", method="find_scrapers"),
    ]

    def find_scrapers(self) -> Data:
        """Return the matching scrapers with their methods, input fields and a sample input."""
        query = str(self.query or "").strip()
        limit = min(max(int(self.max_scrapers or 1), 1), MAX_SCRAPERS_LIMIT)
        try:
            if not query:
                msg = "Enter a site or data type, such as amazon reviews."
                raise BrightDataAPIError(msg, 400)
            matches = search_catalog(query, limit)
            with ThreadPoolExecutor(max_workers=5) as pool:
                methods = list(pool.map(lambda s: scraper_methods(self.api_key, s["scraper_id"]), matches))
        except BrightDataAPIError as exc:
            logger.error(str(exc))
            self.status = str(exc)
            return Data(data={"error": str(exc)}, text_key="error")

        scrapers = [
            {
                "scraper_id": scraper["scraper_id"],
                "name": scraper["name"],
                "domain": scraper["domain"],
                "methods": details,
            }
            for scraper, details in zip(matches, methods, strict=True)
        ]
        output: dict[str, Any] = {"count": len(scrapers), "scrapers": scrapers}
        if not scrapers:
            output["message"] = f"No Bright Data scraper matches {query!r}. Read the site with Bright Data Read Page."
        result = Data(data=output)
        self.status = result
        return result
