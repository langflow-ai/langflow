"""Get the metadata of a video or audio link with Importly."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import BoolInput, FloatInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data

from lfx_bundles.importly.importly_common import (
    API_KEY_INFO,
    DOCUMENTATION_URL,
    ICON,
    URL_INFO,
    WAIT_INFO,
    ImportlyAPIError,
    media_url,
    run_job,
)

DEFAULT_METADATA_WAIT_SECONDS = 90.0


class ImportlyMetadataComponent(Component):
    """Get a media link's metadata through Importly, without downloading the media."""

    display_name = "Importly Metadata"
    description = "Get the title, duration and thumbnail of a video or audio link, or its full metadata."
    documentation = DOCUMENTATION_URL
    icon = ICON
    name = "ImportlyMetadata"

    inputs = [
        SecretStrInput(name="api_key", display_name="Importly API Key", info=API_KEY_INFO, required=True),
        MessageTextInput(name="url", display_name="Media URL", info=URL_INFO, required=True, tool_mode=True),
        BoolInput(
            name="full",
            display_name="Full Metadata",
            info=(
                "Return everything the source knows (description, uploader, stats, thumbnails, download options) "
                "instead of just the title, duration and thumbnail. Slower."
            ),
            value=False,
            advanced=True,
        ),
        FloatInput(
            name="wait_seconds",
            display_name="Wait (seconds)",
            info=WAIT_INFO,
            value=DEFAULT_METADATA_WAIT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Metadata", name="metadata", method="get_metadata"),
    ]

    async def get_metadata(self) -> Data:
        """Return the title as ``text`` and every metadata field in ``data``."""
        path = "/metadata" if self.full else "/metadata/basic"
        try:
            job = await run_job(
                path,
                {"url": media_url(self.url)},
                api_key=self.api_key,
                wait_seconds=float(self.wait_seconds or DEFAULT_METADATA_WAIT_SECONDS),
            )
        except ImportlyAPIError as exc:
            await logger.aerror(str(exc))
            self.status = str(exc)
            return Data(text=str(exc), data={"error": str(exc)})

        result = job.get("result") if isinstance(job.get("result"), dict) else {}
        metadata = Data(text=str(result.get("title") or ""), data={"job_id": job.get("jobId"), **result})
        self.status = metadata
        return metadata
