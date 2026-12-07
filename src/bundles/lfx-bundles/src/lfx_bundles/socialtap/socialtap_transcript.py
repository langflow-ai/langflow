"""Get the transcript of a video or podcast episode with SocialTap."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import DropdownInput, FloatInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data

from lfx_bundles.socialtap.socialtap_common import (
    API_KEY_INFO,
    DOCUMENTATION_URL,
    TRANSCRIPT_TIMEOUT_SECONDS,
    SocialTapAPIError,
    error_data,
    platform_path,
    require_text,
    socialtap_request,
)

TRANSCRIPT_PLATFORMS = [
    "applepodcasts",
    "facebook",
    "instagram",
    "kick",
    "linkedin",
    "reddit",
    "rumble",
    "spotify",
    "tiktok",
    "twitch",
    "x",
    "youtube",
]


class SocialTapTranscriptComponent(Component):
    """Fetch the transcript of one video or podcast episode through SocialTap.

    SocialTap reads the captions, or transcribes the audio when a video has none,
    on its own servers, so this component only sends the link to ``socialtap.dev``.
    """

    display_name = "SocialTap Transcript"
    description = "Get the transcript of a video or podcast episode from its link, on YouTube, TikTok and more."
    documentation = DOCUMENTATION_URL
    icon = "SocialTap"
    name = "SocialTapTranscript"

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
            info="The platform the video or episode is on.",
            options=TRANSCRIPT_PLATFORMS,
            value="youtube",
            tool_mode=True,
        ),
        MessageTextInput(
            name="url",
            display_name="URL",
            info="A link to the video or episode, as people share it, such as a YouTube watch link.",
            required=True,
            tool_mode=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for SocialTap to answer.",
            value=TRANSCRIPT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Transcript", name="transcript", method="get_transcript"),
    ]

    async def get_transcript(self) -> Data:
        """Return the transcript as one ``Data`` with the full text as ``text``."""
        try:
            answer = await socialtap_request(
                platform_path(self.platform, TRANSCRIPT_PLATFORMS, "transcript"),
                api_key=self.api_key,
                timeout=float(self.timeout or TRANSCRIPT_TIMEOUT_SECONDS),
                params={"url": require_text(self.url, "Enter a link to a video or podcast episode.")},
            )
        except SocialTapAPIError as exc:
            await logger.aerror(str(exc))
            self.status = str(exc)
            return error_data(exc)

        transcript = Data(data=answer["data"])
        self.status = transcript
        return transcript
