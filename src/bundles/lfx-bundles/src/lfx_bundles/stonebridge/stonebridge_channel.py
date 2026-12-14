"""Get YouTube channel details with Stonebridge's Actor on Apify."""

from __future__ import annotations

from typing import Any

from lfx.custom.custom_component.component import Component
from lfx.io import BoolInput, IntInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame

from lfx_bundles.stonebridge.stonebridge_common import (
    APIFY_CREDENTIAL_INFO,
    CHANNEL_ACTOR,
    DOCUMENTATION_URL,
    MAX_INPUTS,
    StonebridgeAPIError,
    clamp_int,
    run_actor,
    split_inputs,
)

MAX_CHANNELS_LIMIT = 50
LATEST_VIDEOS = 10


class StonebridgeYouTubeChannelComponent(Component):
    """Get YouTube channel details by link or @handle, or find channels with a search query."""

    display_name = "Stonebridge YouTube Channel"
    description = "Get YouTube channel details, such as subscribers and video count, by link, handle or search."
    documentation = f"{DOCUMENTATION_URL}/youtube-channel-scraper"
    icon = "Captions"
    name = "StonebridgeYouTubeChannel"

    inputs = [
        SecretStrInput(
            name="apify_token",
            display_name="Apify API Token",
            info=APIFY_CREDENTIAL_INFO,
            required=True,
        ),
        MessageTextInput(
            name="channels",
            display_name="Channels",
            info="Channel links or @handles, separated by commas or new lines.",
            tool_mode=True,
        ),
        MessageTextInput(
            name="search_query",
            display_name="Search Query",
            info="Find channels by topic or name instead of, or as well as, the links above.",
            tool_mode=True,
        ),
        IntInput(
            name="max_channels",
            display_name="Max Channels per Search",
            info=f"How many channels to return for the search query, 1 to {MAX_CHANNELS_LIMIT}.",
            value=10,
            advanced=True,
        ),
        IntInput(
            name="min_subscribers",
            display_name="Min Subscribers",
            info="Leave out channels with fewer subscribers than this. 0 keeps every channel.",
            value=0,
            advanced=True,
        ),
        BoolInput(
            name="include_latest_videos",
            display_name="Include Latest Videos",
            info=f"Add each channel's {LATEST_VIDEOS} latest videos in the latestVideos column, at no extra cost.",
            value=False,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Channels", name="channel_details", method="get_channels"),
    ]

    async def get_channels(self) -> DataFrame:
        """Return one row per channel; ``status`` is ``ok`` when the channel could be read."""
        try:
            channels = split_inputs(self.channels)
            search_query = str(self.search_query or "").strip()
            if not channels and not search_query:
                msg = "Enter a channel link or @handle, or a search query."
                raise StonebridgeAPIError(msg)
            if len(channels) > MAX_INPUTS:
                msg = f"Enter at most {MAX_INPUTS} channels per run; got {len(channels)}."
                raise StonebridgeAPIError(msg)
            actor_input: dict[str, Any] = {
                "channels": channels,
                "searchQueries": [search_query] if search_query else [],
                "maxChannelsPerQuery": clamp_int(self.max_channels, 10, 1, MAX_CHANNELS_LIMIT),
                "minSubscribers": clamp_int(self.min_subscribers, 0, 0, 10**12),
                "includeLatestVideos": bool(self.include_latest_videos),
                "maxLatestVideos": LATEST_VIDEOS,
            }
            rows = await run_actor(CHANNEL_ACTOR, actor_input, api_token=self.apify_token)
            if not rows:
                msg = "No channels were found for this input."
                raise StonebridgeAPIError(msg)
        except StonebridgeAPIError as exc:
            await logger.aerror(str(exc))
            self.status = str(exc)
            return DataFrame([Data(data={"error": str(exc)})])
        self.status = f"{sum(row.get('status') == 'ok' for row in rows)} of {len(rows)} channels read."
        return DataFrame([Data(data=row) for row in rows])
