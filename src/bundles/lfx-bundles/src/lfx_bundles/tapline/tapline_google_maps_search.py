"""Search Google Maps places with Tapline."""

from __future__ import annotations

from typing import Any

from lfx.custom.custom_component.component import Component
from lfx.io import FloatInput, IntInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame

from lfx_bundles.tapline.tapline_common import (
    API_KEY_INFO,
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    TaplineAPIError,
    page_info,
    tapline_request,
)

MAX_PLACES_PER_PAGE = 100
LABEL_FIELDS = ("name", "address")


class TaplineGoogleMapsSearchComponent(Component):
    """Search Google Maps for places through Tapline.

    Each run returns one page. Pass the cursor from the **Page Info** output back into
    the **Cursor** input to read the next page; every page costs credits.
    """

    display_name = "Tapline Google Maps Search"
    description = "Find places on Google Maps with their address, phone, website, rating and opening hours."
    documentation = DOCUMENTATION_URL
    icon = "Tapline"
    name = "TaplineGoogleMapsSearch"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Tapline API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        MessageTextInput(
            name="query",
            display_name="Query",
            info="What to search for, as typed in the Google Maps search box, such as 'coffee in Austin TX'.",
            required=True,
            tool_mode=True,
        ),
        IntInput(
            name="limit",
            display_name="Places per Page",
            info=f"How many places to return, from 1 to {MAX_PLACES_PER_PAGE}.",
            value=20,
            tool_mode=True,
        ),
        MessageTextInput(
            name="cursor",
            display_name="Cursor",
            info="The cursor from a previous run's Page Info, to read the next page. Leave empty for the first page.",
            advanced=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="language",
            display_name="Language",
            info="Google language code for the answer's text, such as en or de.",
            value="en",
            advanced=True,
        ),
        MessageTextInput(
            name="region",
            display_name="Region",
            info="Two-letter region code that sets ranking, currency and units, such as us.",
            value="us",
            advanced=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for Tapline to answer.",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Places", name="places", method="get_places", group_outputs=True),
        Output(display_name="Page Info", name="page_info", method="get_page_info", group_outputs=True),
    ]

    def _pre_run_setup(self) -> None:
        """Drop the page kept from an earlier run, so every run searches again."""
        self._page_key = None

    async def _fetch_page(self) -> dict[str, Any]:
        """Fetch the page once per run; both outputs read the same answer."""
        query = str(self.query or "").strip()
        if not query:
            msg = "Enter what to search for, such as 'coffee in Austin TX'."
            raise TaplineAPIError(msg)
        limit = int(self.limit)
        if not 1 <= limit <= MAX_PLACES_PER_PAGE:
            msg = f"Places per Page must be from 1 to {MAX_PLACES_PER_PAGE}; got {limit}."
            raise TaplineAPIError(msg)
        params = {
            "query": query,
            "limit": limit,
            "cursor": str(self.cursor or "").strip(),
            "hl": str(self.language or "").strip(),
            "gl": str(self.region or "").strip(),
        }
        key = tuple(params.values())
        if getattr(self, "_page_key", None) == key:
            return self._page
        body = await tapline_request(
            "/v1/google-maps/search",
            api_key=self.api_key,
            timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
            params=params,
        )
        if not isinstance(body.get("results"), list):
            msg = "Tapline API returned a search answer without a list of results."
            raise TaplineAPIError(msg)
        self._page = body
        self._page_key = key
        return body

    async def get_places(self) -> DataFrame:
        """Return one row per place, with the place name and address as ``text``."""
        try:
            page = await self._fetch_page()
        except TaplineAPIError as exc:
            await logger.aerror(str(exc))
            self.status = str(exc)
            return DataFrame([Data(data={"text": str(exc), "error": str(exc)})])
        places = [
            Data(data={**place, "text": ", ".join(str(place[field]) for field in LABEL_FIELDS if place.get(field))})
            for place in page["results"]
            if isinstance(place, dict)
        ]
        self.status = places
        return DataFrame(places)

    async def get_page_info(self) -> Data:
        """Return the ``cursor`` for the next page and whether ``has_more`` pages exist."""
        try:
            page = await self._fetch_page()
        except TaplineAPIError as exc:
            self.status = str(exc)
            return Data(data={"text": str(exc), "error": str(exc)})
        info = Data(data=page_info(page))
        self.status = info
        return info
