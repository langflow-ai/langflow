"""Search YouTube with Stonebridge's Actor on Apify."""

from __future__ import annotations

from typing import Any

from lfx.custom.custom_component.component import Component
from lfx.io import BoolInput, DropdownInput, IntInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame

from lfx_bundles.stonebridge.stonebridge_common import (
    APIFY_CREDENTIAL_INFO,
    DOCUMENTATION_URL,
    SEARCH_ACTOR,
    StonebridgeAPIError,
    choice,
    clamp_int,
    run_actor,
)

MAX_RESULTS_LIMIT = 50
UPLOAD_DATES = ["any", "hour", "today", "week", "month", "year"]
SORT_ORDERS = ["relevance", "views"]


class StonebridgeYouTubeSearchComponent(Component):
    """Search YouTube and return one row per video, optionally with each video's transcript."""

    display_name = "Stonebridge YouTube Search"
    description = "Search YouTube videos through Apify, optionally with each video's transcript."
    documentation = f"{DOCUMENTATION_URL}/youtube-search-scraper"
    icon = "Captions"
    name = "StonebridgeYouTubeSearch"

    inputs = [
        SecretStrInput(
            name="apify_token",
            display_name="Apify API Token",
            info=APIFY_CREDENTIAL_INFO,
            required=True,
        ),
        MessageTextInput(
            name="query",
            display_name="Search Query",
            info="What to search YouTube for.",
            required=True,
            tool_mode=True,
        ),
        IntInput(
            name="max_results",
            display_name="Max Results",
            info=f"How many videos to return, 1 to {MAX_RESULTS_LIMIT}.",
            value=10,
            advanced=True,
        ),
        DropdownInput(
            name="upload_date",
            display_name="Upload Date",
            info="Only return videos uploaded in this period.",
            options=UPLOAD_DATES,
            value="any",
            advanced=True,
        ),
        DropdownInput(
            name="sort_by",
            display_name="Sort By",
            info="Order results by relevance or by view count.",
            options=SORT_ORDERS,
            value="relevance",
            advanced=True,
        ),
        BoolInput(
            name="include_transcripts",
            display_name="Include Transcripts",
            info="Add each video's transcript in the transcript column. Each transcript costs $0.002 on Apify.",
            value=False,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Results", name="results", method="search_videos"),
    ]

    async def search_videos(self) -> DataFrame:
        """Return one row per video: rank, title, url, channel, views, upload time and duration."""
        try:
            query = str(self.query or "").strip()
            if not query:
                msg = "Enter a search query."
                raise StonebridgeAPIError(msg)
            actor_input: dict[str, Any] = {
                "queries": [query],
                "maxResultsPerQuery": clamp_int(self.max_results, 10, 1, MAX_RESULTS_LIMIT),
                "uploadDate": choice(self.upload_date, UPLOAD_DATES, "any"),
                "sortBy": choice(self.sort_by, SORT_ORDERS, "relevance"),
                "includeTranscripts": bool(self.include_transcripts),
            }
            items = await run_actor(SEARCH_ACTOR, actor_input, api_token=self.apify_token)
            results = [item for item in items if item.get("videoId")]
            if not results:
                errors = [str(item["error"]) for item in items if item.get("error")]
                msg = errors[0] if errors else f"No videos found for: {query}"
                raise StonebridgeAPIError(msg)
        except StonebridgeAPIError as exc:
            await logger.aerror(str(exc))
            self.status = str(exc)
            return DataFrame([Data(data={"error": str(exc)})])
        self.status = f"{len(results)} videos."
        return DataFrame([Data(data=item) for item in results])
