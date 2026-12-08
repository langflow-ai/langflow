"""Read the form submissions a Sitelas site received."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import IntInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame

from lfx_bundles.sitelas.sitelas_common import (
    API_KEY_INFO,
    DOCUMENTATION_URL,
    SITE_ID_INFO,
    SitelasAPIError,
    as_rows,
    path_segment,
    sitelas_request,
)

DEFAULT_LIMIT = 20
MAX_LIMIT = 100


class SitelasListSubmissionsComponent(Component):
    """List a site's newest form submissions as one row per submission."""

    display_name = "Sitelas List Submissions"
    description = "Read the newest contact, quote and booking requests visitors sent through a Sitelas site."
    documentation = DOCUMENTATION_URL
    icon = "Sitelas"
    name = "SitelasListSubmissions"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Sitelas API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        MessageTextInput(
            name="site_id",
            display_name="Site ID",
            info=SITE_ID_INFO,
            required=True,
            tool_mode=True,
        ),
        IntInput(
            name="limit",
            display_name="Limit",
            info="How many, newest first (1-100).",
            value=DEFAULT_LIMIT,
            tool_mode=True,
        ),
        MessageTextInput(
            name="form_type",
            display_name="Form Type",
            info="Optional: only this kind: contact, quote, booking, ...",
            tool_mode=True,
        ),
    ]

    outputs = [
        Output(
            display_name="Submissions",
            name="submissions",
            method="sitelas_list_submissions",
            info=(
                "Read the newest form submissions (contact, quote and booking requests) visitors sent through a "
                "Sitelas site."
            ),
        ),
    ]

    async def sitelas_list_submissions(self) -> DataFrame:
        """Return one row per submission, newest first."""
        try:
            limit = DEFAULT_LIMIT if self.limit in (None, "") else max(1, min(int(self.limit), MAX_LIMIT))
            submissions = as_rows(
                await sitelas_request(
                    "GET",
                    f"/sites/{path_segment(self.site_id, 'site id')}/submissions",
                    api_key=self.api_key,
                    params={"limit": limit, "form_type": str(self.form_type or "").strip()},
                )
            )
        except SitelasAPIError as exc:
            await logger.aerror(exc.message)
            self.status = exc.message
            return DataFrame([Data(data={"text": exc.message, **exc.as_dict()})])
        rows = [Data(data=item) for item in submissions]
        self.status = f"{len(rows)} submission(s)."
        return DataFrame(rows)
