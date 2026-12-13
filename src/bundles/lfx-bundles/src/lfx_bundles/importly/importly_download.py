"""Download a video or audio link to a file with Importly."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import BoolInput, DropdownInput, FloatInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data

from lfx_bundles.importly.importly_common import (
    API_KEY_INFO,
    DEFAULT_WAIT_SECONDS,
    DOCUMENTATION_URL,
    ICON,
    MAX_COST_INFO,
    URL_INFO,
    WAIT_INFO,
    ImportlyAPIError,
    as_dict,
    max_cost,
    media_url,
    run_job,
)

VIDEO_QUALITIES = ["lowest", "144p", "240p", "360p", "480p", "720p", "1080p", "1440p", "2160p", "best"]
AUDIO_FORMATS = ["mp3", "m4a", "opus", "wav", "flac", "original"]


class ImportlyDownloadComponent(Component):
    """Turn a video or audio link into a downloadable file through Importly.

    Importly fetches the media on its own servers and returns a link to the file, so
    this component only sends the URL to ``api.importly.io``.
    """

    display_name = "Importly Download"
    description = (
        "Turn a video or audio link into a file you can download, from YouTube, TikTok, X and 1,000+ other sites."
    )
    documentation = DOCUMENTATION_URL
    icon = ICON
    name = "ImportlyDownload"

    inputs = [
        SecretStrInput(name="api_key", display_name="Importly API Key", info=API_KEY_INFO, required=True),
        MessageTextInput(name="url", display_name="Media URL", info=URL_INFO, required=True, tool_mode=True),
        BoolInput(
            name="audio_only",
            display_name="Audio Only",
            info="Download just the audio, in the Audio Format below.",
            value=False,
        ),
        DropdownInput(
            name="video_quality",
            display_name="Video Quality",
            options=VIDEO_QUALITIES,
            value="720p",
            info="Highest resolution to download, measured on the shorter side. Ignored for audio only.",
            advanced=True,
        ),
        DropdownInput(
            name="audio_format",
            display_name="Audio Format",
            options=AUDIO_FORMATS,
            value="mp3",
            info="Format of the file for audio only. original keeps the source's audio without re-encoding.",
            advanced=True,
        ),
        FloatInput(
            name="max_cost_dollars", display_name="Max Cost (USD)", info=MAX_COST_INFO, value=0.0, advanced=True
        ),
        FloatInput(
            name="wait_seconds",
            display_name="Wait (seconds)",
            info=WAIT_INFO,
            value=DEFAULT_WAIT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="File", name="file", method="download"),
    ]

    async def download(self) -> Data:
        """Return the file link as ``text`` and the file details in ``data``."""
        audio_only = bool(self.audio_only)
        payload = {"url": None, "includeVideo": not audio_only, "maxCostDollars": max_cost(self.max_cost_dollars)}
        if audio_only:
            payload["audioFormat"] = str(self.audio_format or "mp3")
        else:
            payload["videoQuality"] = str(self.video_quality or "720p")
        try:
            payload["url"] = media_url(self.url)
            job = await run_job(
                "/import",
                payload,
                api_key=self.api_key,
                wait_seconds=float(self.wait_seconds or DEFAULT_WAIT_SECONDS),
            )
        except ImportlyAPIError as exc:
            await logger.aerror(str(exc))
            self.status = str(exc)
            return Data(data={"text": str(exc), "error": str(exc)})

        result = as_dict(job.get("result"))
        payload = {"job_id": job.get("jobId"), **result}
        payload.setdefault("text", str(result.get("mediaUrl") or ""))
        file = Data(data=payload)
        self.status = file
        return file
