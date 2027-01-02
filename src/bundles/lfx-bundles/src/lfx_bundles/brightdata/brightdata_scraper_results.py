"""Read the records of a Bright Data scraper run by its snapshot ID."""

from __future__ import annotations

import re

from lfx.custom.custom_component.component import Component
from lfx.io import MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data

from lfx_bundles.brightdata.brightdata_common import API_KEY_INFO, DOCUMENTATION_URL, BrightDataAPIError
from lfx_bundles.brightdata.brightdata_scraper_api import FIELDS_INFO, get_run, run_to_data

_SNAPSHOT_ID = re.compile(r"[A-Za-z0-9_-]+")


class BrightDataScraperResultsComponent(Component):
    """Read a scraper run that needed longer than Run Scraper waited."""

    display_name = "Bright Data Scraper Results"
    description = (
        "Get the records of a Bright Data scraper run that was still collecting. "
        "Reading a run does not start or bill it again."
    )
    documentation = f"{DOCUMENTATION_URL}/products/scrapers/overview"
    icon = "Brightdata"
    name = "BrightDataScraperResults"

    inputs = [
        SecretStrInput(name="api_key", display_name="Bright Data API Key", info=API_KEY_INFO, required=True),
        MessageTextInput(
            name="snapshot_id",
            display_name="Snapshot ID",
            info="The snapshot_id that Bright Data Run Scraper returned.",
            required=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="fields",
            display_name="Fields",
            info=FIELDS_INFO,
            tool_mode=True,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Result", name="result", method="read_scraper_results"),
    ]

    def read_scraper_results(self) -> Data:
        """Return the records of the run, or its status while it is still collecting."""
        snapshot_id = str(self.snapshot_id or "").strip()
        try:
            if not _SNAPSHOT_ID.fullmatch(snapshot_id):
                msg = "Enter the snapshot ID that Bright Data Run Scraper returned."
                raise BrightDataAPIError(msg, 400)
            result = run_to_data(get_run(self.api_key, snapshot_id), self.fields)
        except BrightDataAPIError as exc:
            error = str(exc)
            if exc.status_code == 404:  # noqa: PLR2004
                error = f"No Bright Data scraper run has the snapshot ID {snapshot_id!r}."
            logger.error(error)
            self.status = error
            return Data(data={"error": error}, text_key="error")

        self.status = result
        return result
