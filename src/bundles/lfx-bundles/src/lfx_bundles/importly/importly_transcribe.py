"""Transcribe a video or audio link with Importly."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import DropdownInput, FloatInput, MessageTextInput, Output, SecretStrInput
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
    max_cost,
    media_url,
    run_job,
)

# POST /transcribe can return the finished transcript in the same response when it is ready within this many seconds.
_INLINE_WAIT_SECONDS = 60
MODES = ["auto", "captions", "ai"]


class ImportlyTranscribeComponent(Component):
    """Get the transcript of a video or audio link through Importly.

    Uses the media's captions when it has them and speech-to-text when it doesn't
    (``auto``). Importly reads the media on its own servers, so this component only
    sends the URL to ``api.importly.io``.
    """

    display_name = "Importly Transcribe"
    description = (
        "Get the transcript of a video or audio link, with timestamps, from YouTube, TikTok, podcasts and more."
    )
    documentation = DOCUMENTATION_URL
    icon = ICON
    name = "ImportlyTranscribe"

    inputs = [
        SecretStrInput(name="api_key", display_name="Importly API Key", info=API_KEY_INFO, required=True),
        MessageTextInput(name="url", display_name="Media URL", info=URL_INFO, required=True, tool_mode=True),
        DropdownInput(
            name="mode",
            display_name="Source",
            options=MODES,
            value="auto",
            info=(
                "auto: captions when the media has them, else speech-to-text. "
                "captions: captions only, never paid speech-to-text. ai: always speech-to-text."
            ),
        ),
        MessageTextInput(
            name="language",
            display_name="Language",
            info="Language code of the transcript, such as en or es. Leave empty to detect it.",
            advanced=True,
            tool_mode=True,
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
        Output(display_name="Transcript", name="transcript", method="get_transcript"),
    ]

    async def get_transcript(self) -> Data:
        """Return the transcript as one ``Data`` with the full text as ``text`` and the segments in ``data``."""
        try:
            mode = str(self.mode or "auto").strip()
            if mode not in MODES:
                msg = f"Source must be one of {', '.join(MODES)}; got {mode!r}."
                raise ImportlyAPIError(msg)
            job = await run_job(
                "/transcribe",
                {
                    "url": media_url(self.url),
                    "mode": mode,
                    "language": str(self.language or "").strip(),
                    "maxCostDollars": max_cost(self.max_cost_dollars),
                    "wait": _INLINE_WAIT_SECONDS,
                },
                api_key=self.api_key,
                wait_seconds=float(self.wait_seconds or DEFAULT_WAIT_SECONDS),
            )
        except ImportlyAPIError as exc:
            await logger.aerror(str(exc))
            self.status = str(exc)
            return Data(text=str(exc), data={"error": str(exc)})

        result = job.get("result") if isinstance(job.get("result"), dict) else {}
        extra = result.get("data") if isinstance(result.get("data"), dict) else {}
        data = {key: value for key, value in result.items() if key != "data"}
        data.update(job_id=job.get("jobId"), segments=extra.get("segments", []))
        transcript = Data(text=str(result.get("text") or ""), data=data)
        self.status = transcript
        return transcript
