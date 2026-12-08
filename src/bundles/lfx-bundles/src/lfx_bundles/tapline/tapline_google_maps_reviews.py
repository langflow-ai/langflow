"""List the Google Maps reviews of a place with Tapline."""

from __future__ import annotations

import re
from typing import Any

from lfx.custom.custom_component.component import Component
from lfx.io import DropdownInput, FloatInput, IntInput, MessageTextInput, Output, SecretStrInput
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

REVIEW_SORTS = ["most_relevant", "newest", "highest_rating", "lowest_rating"]
MAX_REVIEWS_PER_PAGE = 60
_FEATURE_ID = re.compile(r"^0x[0-9a-f]{1,16}:0x[0-9a-f]{1,16}$")


class TaplineGoogleMapsReviewsComponent(Component):
    """List one page of a place's Google Maps reviews through Tapline.

    Each run returns one page. Pass the cursor from the **Page Info** output back into
    the **Cursor** input to read the next page; every page costs credits.
    """

    display_name = "Tapline Google Maps Reviews"
    description = "List the reviews of a Google Maps place with their text, rating, date and owner response."
    documentation = DOCUMENTATION_URL
    icon = "Tapline"
    name = "TaplineGoogleMapsReviews"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Tapline API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        MessageTextInput(
            name="feature_id",
            display_name="Place Feature ID",
            info="The feature_id of the place, such as 0x8644ca6bc309e81b:0x1f1a903bbb66839, from the search results.",
            required=True,
            tool_mode=True,
        ),
        DropdownInput(
            name="sort",
            display_name="Sort",
            info="The order of the reviews.",
            options=REVIEW_SORTS,
            value="most_relevant",
            tool_mode=True,
        ),
        IntInput(
            name="limit",
            display_name="Reviews per Page",
            info=f"How many reviews to return, from 1 to {MAX_REVIEWS_PER_PAGE}.",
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
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for Tapline to answer.",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Reviews", name="reviews", method="get_reviews", group_outputs=True),
        Output(display_name="Page Info", name="page_info", method="get_page_info", group_outputs=True),
    ]

    def _pre_run_setup(self) -> None:
        """Drop the page kept from an earlier run, so every run reads the reviews again."""
        self._page_key = None

    async def _fetch_page(self) -> dict[str, Any]:
        """Fetch the page once per run; both outputs read the same answer."""
        feature_id = str(self.feature_id or "").strip().lower()
        if not _FEATURE_ID.match(feature_id):
            msg = f"Enter a Google Maps feature id such as 0x8644ca6bc309e81b:0x1f1a903bbb66839; got {feature_id!r}."
            raise TaplineAPIError(msg)
        sort = str(self.sort or "").strip().lower()
        if sort not in REVIEW_SORTS:
            msg = f"Choose a sort from: {', '.join(REVIEW_SORTS)}; got {sort!r}."
            raise TaplineAPIError(msg)
        limit = int(self.limit)
        if not 1 <= limit <= MAX_REVIEWS_PER_PAGE:
            msg = f"Reviews per Page must be from 1 to {MAX_REVIEWS_PER_PAGE}; got {limit}."
            raise TaplineAPIError(msg)
        params = {
            "sort": sort,
            "limit": limit,
            "cursor": str(self.cursor or "").strip(),
            "hl": str(self.language or "").strip(),
        }
        key = (feature_id, *params.values())
        if getattr(self, "_page_key", None) == key:
            return self._page
        body = await tapline_request(
            f"/v1/google-maps/places/{feature_id}/reviews",
            api_key=self.api_key,
            timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
            params=params,
        )
        if not isinstance(body.get("reviews"), list):
            msg = "Tapline API returned a reviews answer without a list of reviews."
            raise TaplineAPIError(msg)
        self._page = body
        self._page_key = key
        return body

    async def get_reviews(self) -> DataFrame:
        """Return one row per review, with the review text as ``text``."""
        try:
            page = await self._fetch_page()
        except TaplineAPIError as exc:
            await logger.aerror(str(exc))
            self.status = str(exc)
            return DataFrame([Data(data={"text": str(exc), "error": str(exc)})])
        reviews = [
            Data(data={**review, "text": str(review.get("text") or "")})
            for review in page["reviews"]
            if isinstance(review, dict)
        ]
        self.status = reviews
        return DataFrame(reviews)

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
