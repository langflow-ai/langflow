"""List scheduled posts, published posts or drafts on SupaBird."""

from __future__ import annotations

from typing import Any

from lfx.custom.custom_component.component import Component
from lfx.io import DropdownInput, FloatInput, IntInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame

from lfx_bundles.supabird.supabird_common import (
    API_KEY_INFO,
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    SupaBirdAPIError,
    supabird_request,
)

KIND_PATHS = {
    "scheduled": "/v1/posts/scheduled",
    "published": "/v1/posts/published",
    "drafts": "/v1/drafts",
}
# Scheduled and published lists take 1-100 per page; drafts take 1-50.
MAX_LIMIT = {"scheduled": 100, "published": 100, "drafts": 50}


class SupaBirdListPostsComponent(Component):
    """List one page of scheduled posts, published posts or drafts from SupaBird.

    Each run returns one page, newest first. Pass the cursor from the **Page Info**
    output back into the **Cursor** input to read the next page.
    """

    display_name = "SupaBird List Posts"
    description = "List your scheduled posts, published posts or drafts from SupaBird."
    documentation = DOCUMENTATION_URL
    icon = "SupaBird"
    name = "SupaBirdListPosts"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="SupaBird API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        DropdownInput(
            name="kind",
            display_name="Posts",
            info="Which posts to list.",
            options=list(KIND_PATHS),
            value="scheduled",
            tool_mode=True,
        ),
        MessageTextInput(
            name="social_set",
            display_name="Social Set",
            info="The name, id or handle of a social set. Leave empty to list every set.",
            tool_mode=True,
        ),
        IntInput(
            name="limit",
            display_name="Limit",
            info="How many posts to return: 1-100 for scheduled and published, 1-50 for drafts.",
            value=20,
            advanced=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="cursor",
            display_name="Cursor",
            info="The cursor from a previous run's Page Info, to read the next page. Leave empty for the first page.",
            advanced=True,
            tool_mode=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for SupaBird to answer.",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Posts", name="posts", method="get_posts", group_outputs=True),
        Output(display_name="Page Info", name="page_info", method="get_page_info", group_outputs=True),
    ]

    def _pre_run_setup(self) -> None:
        """Drop the page kept from an earlier run, so every run reads the account again."""
        self._page_key = None

    async def _fetch_page(self) -> dict[str, Any]:
        """Fetch the page once per run; both outputs read the same answer, or the same error."""
        kind = str(self.kind or "").strip().lower()
        if kind not in KIND_PATHS:
            msg = f"Choose Posts from: {', '.join(KIND_PATHS)}; got {kind!r}."
            raise SupaBirdAPIError(msg)
        limit = 20 if self.limit is None else int(self.limit)
        if not 1 <= limit <= MAX_LIMIT[kind]:
            msg = f"Limit must be from 1 to {MAX_LIMIT[kind]} for {kind} posts; got {limit}."
            raise SupaBirdAPIError(msg)
        params = {
            "social_set": str(self.social_set or "").strip(),
            "limit": limit,
            "cursor": str(self.cursor or "").strip(),
        }
        key = (kind, *params.values())
        if getattr(self, "_page_key", None) != key:
            self._page_key = key
            try:
                page = await supabird_request(
                    "GET",
                    KIND_PATHS[kind],
                    api_key=self.api_key,
                    timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
                    params=params,
                )
                if not isinstance(page.get("data"), list):
                    msg = "SupaBird API returned a list answer without a data list."
                    raise SupaBirdAPIError(msg)
                self._page = page
                self._page_error = None
            except SupaBirdAPIError as exc:
                self._page = None
                self._page_error = exc
        if self._page_error is not None:
            raise self._page_error
        return self._page

    async def get_posts(self) -> DataFrame:
        """Return one row per post, with the post text as ``text``."""
        try:
            page = await self._fetch_page()
        except SupaBirdAPIError as exc:
            await logger.aerror(str(exc))
            self.status = str(exc)
            return DataFrame([Data(text=str(exc), data={"error": str(exc)})])
        posts = [
            Data(text=str(item.get("text") or item.get("content") or ""), data=item)
            for item in page["data"]
            if isinstance(item, dict)
        ]
        self.status = posts
        return DataFrame(posts)

    async def get_page_info(self) -> Data:
        """Return the ``cursor`` for the next page and whether ``has_more`` pages exist."""
        try:
            page = await self._fetch_page()
        except SupaBirdAPIError as exc:
            self.status = str(exc)
            return Data(text=str(exc), data={"error": str(exc)})
        info = Data(data={"cursor": page.get("next_cursor"), "has_more": bool(page.get("has_more"))})
        self.status = info
        return info
