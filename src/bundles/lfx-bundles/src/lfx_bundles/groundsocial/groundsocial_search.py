"""Search a social platform or Google with Groundsocial."""

from __future__ import annotations

from typing import NamedTuple

from lfx.custom.custom_component.component import Component
from lfx.io import DropdownInput, FloatInput, IntInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data

from lfx_bundles.groundsocial.groundsocial_common import (
    API_KEY_INFO,
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    GroundsocialAPIError,
    groundsocial_request,
)


class SearchTarget(NamedTuple):
    """Where one platform's search lives and how it takes the query and the result count."""

    path: str
    query_param: str
    limit_param: str | None
    max_limit: int


SEARCH_TARGETS: dict[str, SearchTarget] = {
    "reddit": SearchTarget("/v1/reddit/search/posts", "q", "limit", 100),
    "youtube": SearchTarget("/v1/youtube/search", "q", None, 0),
    "tiktok": SearchTarget("/v1/tiktok/search/videos", "q", None, 0),
    "hackernews": SearchTarget("/v1/hackernews/search", "q", "hitsPerPage", 1000),
    "bluesky": SearchTarget("/v1/bluesky/search/posts", "q", "limit", 100),
    "google": SearchTarget("/v1/google/search", "q", "num", 100),
    "google_news": SearchTarget("/v1/google/search/news", "q", "num", 10),
}
SEARCH_PLATFORMS = list(SEARCH_TARGETS)
DEFAULT_LIMIT = 10


class GroundsocialSearchComponent(Component):
    """Run one search on Reddit, YouTube, TikTok, Hacker News, Bluesky, Google or Google News.

    The result is the platform's own JSON (a Reddit Listing, Hacker News search hits,
    Google results and so on), returned as one ``Data``.
    """

    display_name = "Groundsocial Search"
    description = "Search Reddit, YouTube, TikTok, Hacker News, Bluesky, Google or Google News."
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
        DropdownInput(
            name="platform",
            display_name="Platform",
            info="Where to search.",
            options=SEARCH_PLATFORMS,
            value="reddit",
            tool_mode=True,
        ),
        MessageTextInput(
            name="query",
            display_name="Query",
            info="What to search for. Each platform's own search operators work.",
            required=True,
            tool_mode=True,
        ),
        IntInput(
            name="limit",
            display_name="Max Results",
            info="How many results to ask for, where the platform takes a count "
            "(Reddit, Hacker News, Bluesky, Google, Google News). YouTube and TikTok return one page.",
            value=DEFAULT_LIMIT,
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

    async def search(self) -> Data:
        """Return the search results as one ``Data`` holding the platform's JSON."""
        try:
            platform = str(self.platform or "").strip().lower()
            target = SEARCH_TARGETS.get(platform)
            if target is None:
                msg = f"Choose a platform from: {', '.join(SEARCH_PLATFORMS)}; got {platform!r}."
                raise GroundsocialAPIError(msg)
            query = str(self.query or "").strip()
            if not query:
                msg = "Enter a search query."
                raise GroundsocialAPIError(msg)
            params: dict[str, object] = {target.query_param: query}
            if target.limit_param:
                limit = DEFAULT_LIMIT if self.limit in (None, "") else int(self.limit)
                params[target.limit_param] = max(1, min(limit, target.max_limit))
            data = await groundsocial_request(
                target.path,
                api_key=self.api_key,
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
                params=params,
            )
        except GroundsocialAPIError as exc:
            await logger.aerror(str(exc))
            self.status = str(exc)
            return Data(text=str(exc), data={"error": str(exc)})

        results = Data(data=data)
        self.status = results
        return results
