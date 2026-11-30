"""Get the transcript of a video from its URL with Groundsocial."""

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

SUPPORTED = "YouTube videos and Shorts, TikTok videos and Reddit video posts"


def transcript_path(host: str, url: str) -> str:
    """Return the Groundsocial transcript path for a video URL on ``host``."""
    segment = path_segment(url)
    if host_matches(host, "youtube.com", "youtu.be"):
        return f"/v1/youtube/videos/{segment}/transcript"
    if host_matches(host, "tiktok.com"):
        return f"/v1/tiktok/videos/{segment}/transcript"
    if host_matches(host, "reddit.com", "redd.it"):
        return f"/v1/reddit/posts/{segment}/transcript"
    msg = f"Groundsocial Transcript reads {SUPPORTED}; {host!r} is not one of them."
    raise GroundsocialAPIError(msg)


class GroundsocialTranscriptComponent(Component):
    """Fetch one video's transcript through Groundsocial.

    The ``text`` of the result is the full transcript; the data also holds the
    timestamped segments and the language, in the platform's own field names.
    """

    display_name = "Groundsocial Transcript"
    description = "Get the transcript of a YouTube, TikTok or Reddit video from its URL."
    documentation = DOCUMENTATION_URL
    icon = "Share2"
    name = "GroundsocialTranscript"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Groundsocial API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        MessageTextInput(
            name="url",
            display_name="Video URL",
            info=f"The http(s) URL of the video: {SUPPORTED}.",
            required=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="language",
            display_name="Language",
            info="Language code of the transcript, such as en or es. Leave empty for the video's default.",
            advanced=True,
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
        Output(display_name="Transcript", name="transcript", method="get_transcript"),
    ]

    async def get_transcript(self) -> Data:
        """Return the transcript as one ``Data`` with the full text as ``text``."""
        try:
            url, host = parse_http_url(self.url, "https://www.youtube.com/watch?v=...")
            data = await groundsocial_request(
                transcript_path(host, url),
                api_key=self.api_key,
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
                params={"language": str(self.language or "").strip()},
            )
        except GroundsocialAPIError as exc:
            await logger.aerror(str(exc))
            self.status = str(exc)
            return Data(text=str(exc), data={"error": str(exc)})

        transcript = Data(text=str(data.get("text") or ""), data=data)
        self.status = transcript
        return transcript
