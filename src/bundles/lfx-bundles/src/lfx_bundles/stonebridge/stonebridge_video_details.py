"""Get YouTube video details with Stonebridge's Actor on Apify."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import BoolInput, IntInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame

from lfx_bundles.stonebridge.stonebridge_common import (
    APIFY_CREDENTIAL_INFO,
    DOCUMENTATION_URL,
    VIDEO_DETAILS_ACTOR,
    StonebridgeAPIError,
    clamp_int,
    require_inputs,
    run_actor,
)

MAX_VIDEOS_PER_SOURCE = 100


class StonebridgeYouTubeVideoDetailsComponent(Component):
    """Get the details of YouTube videos: views, likes, comment count, publish date, duration and channel."""

    display_name = "Stonebridge YouTube Video Details"
    description = "Get the views, likes, publish date, duration and channel of YouTube videos through Apify."
    documentation = f"{DOCUMENTATION_URL}/youtube-video-details-scraper"
    icon = "Captions"
    name = "StonebridgeYouTubeVideoDetails"

    inputs = [
        SecretStrInput(
            name="apify_token",
            display_name="Apify API Token",
            info=APIFY_CREDENTIAL_INFO,
            required=True,
        ),
        MessageTextInput(
            name="videos",
            display_name="Videos",
            info=(
                "YouTube video links or 11-character video IDs, separated by commas or new lines. "
                "A channel or playlist link returns its latest videos."
            ),
            required=True,
            tool_mode=True,
        ),
        BoolInput(
            name="include_transcripts",
            display_name="Include Transcripts",
            info="Add each video's transcript in the transcript column. Each transcript costs $0.002 on Apify.",
            value=False,
            advanced=True,
        ),
        IntInput(
            name="max_videos",
            display_name="Videos per Channel or Playlist",
            info=(
                "How many of the latest videos to take from each channel or playlist link, "
                f"1 to {MAX_VIDEOS_PER_SOURCE}."
            ),
            value=10,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Videos", name="video_details", method="get_video_details"),
    ]

    async def get_video_details(self) -> DataFrame:
        """Return one row per video; ``status`` is ``ok`` when the video could be read."""
        try:
            actor_input = {
                "videos": require_inputs(self.videos, "YouTube video link or video ID"),
                "maxVideosPerSource": clamp_int(self.max_videos, 10, 1, MAX_VIDEOS_PER_SOURCE),
                "includeTranscripts": bool(self.include_transcripts),
            }
            rows = await run_actor(VIDEO_DETAILS_ACTOR, actor_input, api_token=self.apify_token)
            if not rows:
                msg = "No videos were found for this input."
                raise StonebridgeAPIError(msg)
        except StonebridgeAPIError as exc:
            await logger.aerror(str(exc))
            self.status = str(exc)
            return DataFrame([Data(data={"error": str(exc)})])
        self.status = f"{sum(row.get('status') == 'ok' for row in rows)} of {len(rows)} videos read."
        return DataFrame([Data(data=row) for row in rows])
