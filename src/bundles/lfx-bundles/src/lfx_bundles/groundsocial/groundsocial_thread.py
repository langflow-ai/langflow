"""Read a post with its comments from its URL with Groundsocial."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import FloatInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data

from lfx_bundles.groundsocial.groundsocial_common import (
    API_KEY_INFO,
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    GroundsocialAPIError,
    groundsocial_request,
    host_matches,
    parse_http_url,
    path_segment,
)

SUPPORTED = "Reddit posts, Hacker News items, YouTube videos and TikTok videos"


def thread_path(host: str, url: str) -> str:
    """Return the Groundsocial path that reads the comments for a post URL on ``host``."""
    segment = path_segment(url)
    if host_matches(host, "reddit.com", "redd.it"):
        return f"/v1/reddit/posts/{segment}"
    if host_matches(host, "news.ycombinator.com"):
        return f"/v1/hackernews/items/{segment}/comments"
    if host_matches(host, "youtube.com", "youtu.be"):
        return f"/v1/youtube/videos/{segment}/comments"
    if host_matches(host, "tiktok.com"):
        return f"/v1/tiktok/videos/{segment}/comments"
    msg = f"Groundsocial Thread reads {SUPPORTED}; {host!r} is not one of them."
    raise GroundsocialAPIError(msg)


class GroundsocialThreadComponent(Component):
    """Fetch a post and its comments from the post's URL.

    Reddit returns the post with its full comment tree, Hacker News the item's
    comments, YouTube and TikTok the first page of a video's comments, each in the
    platform's own JSON.
    """

    display_name = "Groundsocial Thread"
    description = "Read a Reddit, Hacker News, YouTube or TikTok post's comments from its URL."
    documentation = DOCUMENTATION_URL
    icon = "Share2"
    name = "GroundsocialThread"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Groundsocial API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        MessageTextInput(
            name="url",
            display_name="Post URL",
            info=f"The http(s) URL of the post: {SUPPORTED}.",
            required=True,
            tool_mode=True,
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
        Output(display_name="Thread", name="thread", method="get_thread"),
    ]

    async def get_thread(self) -> Data:
        """Return the post and comments as one ``Data`` holding the platform's JSON."""
        try:
            url, host = parse_http_url(self.url, "https://www.reddit.com/r/python/comments/abc123/")
            data = await groundsocial_request(
                thread_path(host, url),
                api_key=self.api_key,
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
            )
        except GroundsocialAPIError as exc:
            await logger.aerror(str(exc))
            self.status = str(exc)
            return Data(text=str(exc), data={"error": str(exc)})

        thread = Data(data=data)
        self.status = thread
        return thread
