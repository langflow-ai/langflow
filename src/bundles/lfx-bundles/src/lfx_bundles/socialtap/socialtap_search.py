"""Search the posts on a social media platform with SocialTap."""

from __future__ import annotations

from typing import Any

from lfx.custom.custom_component.component import Component
from lfx.io import DropdownInput, FloatInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data  # noqa: TC002
from lfx.schema.dataframe import DataFrame

from lfx_bundles.socialtap.socialtap_common import (
    API_KEY_INFO,
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    PageCache,
    SocialTapAPIError,
    error_data,
    page_info,
    page_rows,
    platform_path,
    require_text,
)

SEARCH_PLATFORMS = [
    "bluesky",
    "cosmos",
    "facebook",
    "instagram",
    "linkedin",
    "reddit",
    "rumble",
    "threads",
    "tiktok",
    "x",
    "youtube",
]


class SocialTapSearchPostsComponent(Component):
    """Search a platform's posts through SocialTap.

    Each run returns one page. Pass the ``next_cursor`` from the **Page Info** output
    back into the **Cursor** input to read the next page; every page uses credits.
    """

    display_name = "SocialTap Search Posts"
    description = "Search the posts on TikTok, Instagram, YouTube, Reddit, X and more."
    documentation = DOCUMENTATION_URL
    icon = "SocialTap"
    name = "SocialTapSearchPosts"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="SocialTap API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        DropdownInput(
            name="platform",
            display_name="Platform",
            info="The platform to search.",
            options=SEARCH_PLATFORMS,
            value="tiktok",
            tool_mode=True,
        ),
        MessageTextInput(
            name="query",
            display_name="Search Query",
            info="Words or a phrase to search the platform's posts for.",
            required=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="cursor",
            display_name="Cursor",
            info="The next_cursor from a previous run's Page Info, to read the next page. Leave empty for the first.",
            advanced=True,
            tool_mode=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for SocialTap to answer.",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Posts", name="posts", method="search_posts", group_outputs=True),
        Output(display_name="Page Info", name="page_info", method="get_page_info", group_outputs=True),
    ]

    def _pre_run_setup(self) -> None:
        self._pages = PageCache()

    async def _fetch_page(self) -> dict[str, Any]:
        # An agent's tool call runs the output on a fresh copy that skipped _pre_run_setup.
        if getattr(self, "_pages", None) is None:
            self._pre_run_setup()
        return await self._pages.fetch(
            platform_path(self.platform, SEARCH_PLATFORMS, "search_posts"),
            api_key=self.api_key,
            timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
            params={
                "query": require_text(self.query, "Enter a search query."),
                "cursor": str(self.cursor or "").strip(),
            },
        )

    async def search_posts(self) -> DataFrame:
        """Return one row per post found, with the post's text as ``text``."""
        try:
            page = await self._fetch_page()
        except SocialTapAPIError as exc:
            await logger.aerror(str(exc))
            self.status = str(exc)
            return DataFrame([error_data(exc)])
        posts = page_rows(page)
        self.status = posts
        return posts

    async def get_page_info(self) -> Data:
        """Return the ``next_cursor`` for the next page and whether ``has_more`` pages exist."""
        try:
            page = await self._fetch_page()
        except SocialTapAPIError as exc:
            self.status = str(exc)
            return error_data(exc)
        info = page_info(page)
        self.status = info
        return info
