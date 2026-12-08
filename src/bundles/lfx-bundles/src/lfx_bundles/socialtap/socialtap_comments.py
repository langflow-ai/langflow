"""List the comments on a social media post with SocialTap."""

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

COMMENTS_PLATFORMS = [
    "bluesky",
    "facebook",
    "fandom",
    "hackernews",
    "instagram",
    "linkedin",
    "reddit",
    "rumble",
    "snapchat",
    "threads",
    "tiktok",
    "x",
    "youtube",
]


class SocialTapCommentsComponent(Component):
    """List one page of a post's comments through SocialTap.

    Each run returns one page. Pass the ``next_cursor`` from the **Page Info** output
    back into the **Cursor** input to read the next page; every page uses credits.
    """

    display_name = "SocialTap Comments"
    description = "List the comments on a post or video on TikTok, Instagram, YouTube, Reddit and more."
    documentation = DOCUMENTATION_URL
    icon = "SocialTap"
    name = "SocialTapComments"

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
            info="The platform the post is on.",
            options=COMMENTS_PLATFORMS,
            value="tiktok",
            tool_mode=True,
        ),
        MessageTextInput(
            name="url",
            display_name="Post URL",
            info="A link to the post or video, as people share it.",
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
        Output(display_name="Comments", name="comments", method="get_comments", group_outputs=True),
        Output(display_name="Page Info", name="page_info", method="get_page_info", group_outputs=True),
    ]

    def _pre_run_setup(self) -> None:
        self._pages = PageCache()

    async def _fetch_page(self) -> dict[str, Any]:
        # An agent's tool call runs the output on a fresh copy that skipped _pre_run_setup.
        if getattr(self, "_pages", None) is None:
            self._pre_run_setup()
        return await self._pages.fetch(
            platform_path(self.platform, COMMENTS_PLATFORMS, "comments"),
            api_key=self.api_key,
            timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
            params={
                "url": require_text(self.url, "Enter a link to a post or video."),
                "cursor": str(self.cursor or "").strip(),
            },
        )

    async def get_comments(self) -> DataFrame:
        """Return one row per comment, with the comment's text as ``text``."""
        try:
            page = await self._fetch_page()
        except SocialTapAPIError as exc:
            await logger.aerror(str(exc))
            self.status = str(exc)
            return DataFrame([error_data(exc)])
        comments = page_rows(page)
        self.status = comments
        return comments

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
