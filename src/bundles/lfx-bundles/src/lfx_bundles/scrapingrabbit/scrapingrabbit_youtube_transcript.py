"""Get the transcript of a YouTube video with ScrapingRabbit."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import FloatInput, MessageTextInput, Output, SecretStrInput
from lfx.schema.data import Data

from lfx_bundles.scrapingrabbit.scrapingrabbit_common import (
    API_KEY_INFO,
    DEFAULT_TIMEOUT_SECONDS,
    ScrapingRabbitAPIError,
    error_data,
    request_object,
    require_text,
)


class ScrapingRabbitYouTubeTranscriptComponent(Component):
    """Return a YouTube video's captions as text and as timed segments."""

    display_name = "ScrapingRabbit YouTube Transcript"
    description = "Get the transcript of a YouTube video with timestamps."
    documentation = "https://scrapingrabbit.com/apis/youtube-transcript"
    icon = "Rabbit"
    name = "ScrapingRabbitYouTubeTranscript"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="ScrapingRabbit API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        MessageTextInput(
            name="url",
            display_name="Video URL",
            info="A YouTube video link (watch, youtu.be, Shorts or embed) or a video ID.",
            required=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="language",
            display_name="Language",
            info="Caption language code, such as de or pt-BR. Leave empty for English or the video's own captions.",
            advanced=True,
            tool_mode=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for ScrapingRabbit to answer.",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Transcript", name="transcript", method="get_transcript"),
    ]

    async def get_transcript(self) -> Data:
        """Return the transcript as one ``Data``; the full text is the ``text``."""
        try:
            url = require_text(self.url, "Video URL", "https://www.youtube.com/watch?v=dQw4w9WgXcQ")
            language = str(self.language or "").strip()
            data = await request_object(self, "/youtube/transcript", {"url": url, "language": language})
            segments = data.get("transcript")
            if not isinstance(segments, list):
                msg = "ScrapingRabbit returned an answer without a list of transcript segments."
                raise ScrapingRabbitAPIError(msg)
        except ScrapingRabbitAPIError as exc:
            return await error_data(self, exc)

        lines = [str(segment.get("text") or "") for segment in segments if isinstance(segment, dict)]
        result = Data(data={**data, "text": " ".join(lines)})
        self.status = result
        return result
