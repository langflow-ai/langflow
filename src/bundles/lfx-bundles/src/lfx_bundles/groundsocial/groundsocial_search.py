"""Search public posts across social platforms with Groundsocial."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import DropdownInput, FloatInput, IntInput, MessageTextInput, MultiselectInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame

from lfx_bundles.groundsocial.groundsocial_common import (
    API_KEY_INFO,
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    GroundsocialAPIError,
    groundsocial_request,
)

SEARCH_PLATFORMS = [
    "reddit",
    "x",
    "bluesky",
    "threads",
    "tiktok",
    "youtube",
    "hackernews",
    "pinterest",
    "stackoverflow",
    "github",
    "facebook",
    "rumble",
    "polymarket",
]
DEFAULT_PLATFORMS = ["reddit", "hackernews", "bluesky", "threads", "youtube"]
SORT_OPTIONS = ["relevance", "date", "engagement"]
MAX_LIMIT = 500


class GroundsocialSearchComponent(Component):
    """Search one query across social platforms and return one merged list of posts."""

    display_name = "Groundsocial Social Search"
    description = (
        "Search Reddit, X, Bluesky, Threads, TikTok, YouTube, Hacker News and more at once, "
        "as one list of posts with links, authors, dates and engagement."
    )
    documentation = DOCUMENTATION_URL
    icon = "Share2"
    name = "GroundsocialSearch"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Groundsocial API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        MessageTextInput(
            name="query",
            display_name="Query",
            info="The words to search for, for example: notion alternative.",
            required=True,
            tool_mode=True,
        ),
        MultiselectInput(
            name="platforms",
            display_name="Platforms",
            info="Platforms to search. Each platform that answers is charged at its own price; X search is 10 credits.",
            options=SEARCH_PLATFORMS,
            value=DEFAULT_PLATFORMS,
        ),
        MessageTextInput(
            name="since",
            display_name="Since",
            info="Only posts on or after this date: YYYY-MM-DD or ISO 8601. Leave empty for no lower bound.",
            tool_mode=True,
            advanced=True,
        ),
        DropdownInput(
            name="sort",
            display_name="Sort",
            info="relevance (each platform's own ranking), date (newest first) or engagement.",
            options=SORT_OPTIONS,
            value="relevance",
            advanced=True,
        ),
        IntInput(
            name="limit",
            display_name="Max Results",
            info=f"Rows to return, 1 to {MAX_LIMIT}.",
            value=25,
            advanced=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for Groundsocial to answer.",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Results", name="results", method="search"),
    ]

    def _params(self) -> dict[str, object]:
        query = str(self.query or "").strip()
        if not query:
            msg = "Enter a search query."
            raise GroundsocialAPIError(msg)
        platforms = [str(p).strip().lower() for p in (self.platforms or []) if str(p).strip()]
        unknown = [p for p in platforms if p not in SEARCH_PLATFORMS]
        if unknown:
            msg = f"Unknown platforms: {', '.join(unknown)}. Choose from: {', '.join(SEARCH_PLATFORMS)}."
            raise GroundsocialAPIError(msg)
        sort = str(self.sort or "relevance").strip().lower()
        if sort not in SORT_OPTIONS:
            msg = f"Choose a sort from: {', '.join(SORT_OPTIONS)}; got {sort!r}."
            raise GroundsocialAPIError(msg)
        limit = max(1, min(int(self.limit or 25), MAX_LIMIT))
        return {
            "query": query,
            "platforms": ",".join(platforms) if platforms else None,
            "since": str(self.since or "").strip() or None,
            "sort": sort,
            "limit": limit,
        }

    async def search(self) -> DataFrame:
        """Return one row per post; ``text`` holds the post's text, or its title when it has none."""
        try:
            body = await groundsocial_request(
                "/v1/search/everywhere",
                api_key=self.api_key,
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
                params=self._params(),
            )
            results = body.get("results")
            if not isinstance(results, list):
                msg = "Groundsocial API returned a search answer without a list of results."
                raise GroundsocialAPIError(msg)
        except GroundsocialAPIError as exc:
            await logger.aerror(str(exc))
            self.status = str(exc)
            return DataFrame([Data(text=str(exc), data={"error": str(exc)})])
        # Reddit and Hacker News stories carry their words in ``title``; posts elsewhere in ``text``.
        rows = [
            Data(data={**row, "text": str(row.get("text") or row.get("title") or "")})
            for row in results
            if isinstance(row, dict)
        ]
        self.status = f"{len(rows)} results"
        return DataFrame(rows)
