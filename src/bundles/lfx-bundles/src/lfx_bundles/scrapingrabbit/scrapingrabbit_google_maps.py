"""Search businesses on Google Maps with ScrapingRabbit."""

from __future__ import annotations

from typing import Any

from lfx.custom.custom_component.component import Component
from lfx.io import FloatInput, IntInput, MessageTextInput, Output, SecretStrInput
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame

from lfx_bundles.scrapingrabbit.scrapingrabbit_common import (
    API_KEY_INFO,
    DEFAULT_TIMEOUT_SECONDS,
    ScrapingRabbitAPIError,
    error_data,
    request_object,
    require_text,
)

MAX_PAGE = 10


class ScrapingRabbitGoogleMapsComponent(Component):
    """List one page of businesses that Google Maps shows for a search."""

    display_name = "ScrapingRabbit Google Maps"
    description = "Find local businesses on Google Maps with address, phone, website, rating and coordinates."
    documentation = "https://scrapingrabbit.com/apis/google-maps-business-search"
    icon = "Rabbit"
    name = "ScrapingRabbitGoogleMaps"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="ScrapingRabbit API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        MessageTextInput(
            name="query",
            display_name="Search Query",
            info="What to find and where, such as coffee in austin tx.",
            required=True,
            tool_mode=True,
        ),
        IntInput(
            name="page",
            display_name="Page",
            info="Page of results, 1 to 10, with about 20 businesses each. Read on while Page Info has more pages.",
            value=1,
            advanced=True,
            tool_mode=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for ScrapingRabbit to answer.",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Businesses", name="businesses", method="search_businesses", group_outputs=True),
        Output(display_name="Page Info", name="page_info", method="get_page_info", group_outputs=True),
    ]

    def _pre_run_setup(self) -> None:
        """Drop the page kept from an earlier run, so every run sends a new request."""
        self._page_key = None

    async def _fetch_page(self) -> dict[str, Any]:
        """Fetch the page once per run; both outputs read the same answer or the same failure.

        The outcome is kept only for the run and the inputs it was fetched with, so a
        new run, or another query or page, sends a new request.
        """
        query = require_text(self.query, "Search Query", "coffee in austin tx")
        page = int(self.page or 1)
        if not 1 <= page <= MAX_PAGE:
            msg = f"Page must be between 1 and {MAX_PAGE}; got {page}."
            raise ScrapingRabbitAPIError(msg)
        key = (query, page)
        if getattr(self, "_page_key", None) != key:
            data: dict[str, Any] = {}
            error = ""
            try:
                data = await request_object(self, "/google/maps", {"query": query, "page": page})
            except ScrapingRabbitAPIError as exc:
                error = str(exc)
            else:
                if not isinstance(data.get("local_results"), list):
                    error = "ScrapingRabbit returned an answer without a list of businesses."
            self._page = data
            self._page_error = error
            self._page_key = key
        if self._page_error:
            raise ScrapingRabbitAPIError(self._page_error)
        return self._page

    async def search_businesses(self) -> DataFrame:
        """Return one row per business, with the business name as ``text``."""
        try:
            page = await self._fetch_page()
        except ScrapingRabbitAPIError as exc:
            return DataFrame([await error_data(self, exc)])
        results = [item for item in page["local_results"] if isinstance(item, dict)]
        businesses = [Data(data={**item, "text": str(item.get("title") or "")}) for item in results]
        self.status = businesses
        return DataFrame(businesses)

    async def get_page_info(self) -> Data:
        """Return the ``page`` that was read and whether ``has_more`` pages exist."""
        try:
            page = await self._fetch_page()
        except ScrapingRabbitAPIError as exc:
            return await error_data(self, exc)
        info = Data(data={"page": page.get("page"), "has_more": bool(page.get("has_more"))})
        self.status = info
        return info
