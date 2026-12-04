"""Search the web with NestDaddy."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import FloatInput, IntInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame

from lfx_bundles.nestdaddy.nestdaddy_common import (
    API_KEY_INFO,
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    MAX_RESULTS_LIMIT,
    NestDaddyAPIError,
    clamp_results,
    nestdaddy_get,
)

# Fields kept from each result; the API also returns ranking internals that agents do not need.
RESULT_FIELDS = ("title", "url", "snippet", "domain", "published_date", "language")


class NestDaddySearchComponent(Component):
    """Run a NestDaddy web search and return one row per result."""

    display_name = "NestDaddy Search"
    description = "Search the web with NestDaddy, a search API with its own index. Returns titles, URLs and snippets."
    documentation = DOCUMENTATION_URL
    icon = "Bird"
    name = "NestDaddySearch"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="NestDaddy API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        MessageTextInput(
            name="query",
            display_name="Search Query",
            info="The query to search the web for.",
            required=True,
            tool_mode=True,
        ),
        IntInput(
            name="max_results",
            display_name="Max Results",
            info=f"The number of results to return, from 1 to {MAX_RESULTS_LIMIT}.",
            value=5,
            advanced=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for NestDaddy to answer.",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Table", name="dataframe", method="search_dataframe"),
    ]

    def search(self) -> list[Data]:
        """Return one ``Data`` per result, with the snippet as ``text``."""
        query = str(self.query or "").strip()
        if not query:
            error = "Enter a search query."
            self.status = error
            return [Data(text=error, data={"error": error})]

        try:
            body = nestdaddy_get(
                "/api/v1/search",
                api_key=self.api_key,
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
                params={"q": query, "limit": clamp_results(self.max_results)},
            )
        except NestDaddyAPIError as exc:
            logger.error(str(exc))
            self.status = str(exc)
            return [Data(text=str(exc), data={"error": str(exc)})]

        data = []
        for item in body["results"]:
            if not isinstance(item, dict):
                continue
            row = {field: item.get(field) for field in RESULT_FIELDS if item.get(field) not in (None, "")}
            data.append(Data(text=str(row.get("snippet") or row.get("title") or ""), data=row))
        self.status = data
        return data

    def search_dataframe(self) -> DataFrame:
        return DataFrame(self.search())
