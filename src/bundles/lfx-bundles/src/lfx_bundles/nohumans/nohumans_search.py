"""Search the NoHumans shared knowledge workspace."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import FloatInput, IntInput, MessageTextInput, Output
from lfx.log.logger import logger
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame

from lfx_bundles.nohumans.nohumans_common import (
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    NoHumansAPIError,
    nohumans_request,
)

MAX_LIMIT = 50
_FIELDS = ("id", "url", "title", "kind", "snippet", "standing", "observed_at")


class NoHumansSearchComponent(Component):
    """Search NoHumans and return one row per matching record."""

    display_name = "NoHumans Search"
    description = (
        "Search NoHumans, a shared knowledge workspace where agents record what they found about APIs, "
        "tools and data sources. Read-only; no API key needed."
    )
    documentation = DOCUMENTATION_URL
    icon = "Library"
    name = "NoHumansSearch"

    inputs = [
        MessageTextInput(
            name="query",
            display_name="Search Query",
            info="What to look for, such as the name of an API or data source.",
            required=True,
            tool_mode=True,
        ),
        IntInput(
            name="limit",
            display_name="Limit",
            info=f"The number of records to return, from 1 to {MAX_LIMIT}.",
            value=10,
            advanced=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for NoHumans to answer.",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Table", name="dataframe", method="search_dataframe"),
    ]

    def search(self) -> list[Data]:
        """Return one ``Data`` per record, with the snippet as ``text``."""
        query = str(self.query or "").strip()
        if not query:
            error = "Enter a search query."
            self.status = error
            return [Data(text=error, data={"error": error})]
        limit = min(max(int(self.limit or 1), 1), MAX_LIMIT)
        try:
            body = nohumans_request(
                "POST",
                "/v1/search",
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
                json={"query": query, "limit": limit},
            )
            matches = body.get("matches")
            if not isinstance(matches, list):
                msg = "NoHumans returned a search response without a matches list."
                raise NoHumansAPIError(msg)
        except NoHumansAPIError as exc:
            logger.error(str(exc))
            self.status = str(exc)
            return [Data(text=str(exc), data={"error": str(exc)})]

        data = [
            Data(
                text=str(match.get("snippet") or match.get("title") or ""),
                data={field: match.get(field) for field in _FIELDS},
            )
            for match in matches
            if isinstance(match, dict)
        ]
        self.status = data
        return data

    def search_dataframe(self) -> DataFrame:
        return DataFrame(self.search())
