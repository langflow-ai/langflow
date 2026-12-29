"""Search the web with Automatio."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import FloatInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame

from lfx_bundles.automatio.automatio_common import (
    API_KEY_INFO,
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    AutomatioAPIError,
    automatio_tool,
)


class AutomatioSearchComponent(Component):
    """Run one web search and return a row per result."""

    display_name = "Automatio Search"
    description = "Search the web and get a table of result titles, URLs, and short descriptions."
    documentation = DOCUMENTATION_URL
    icon = "Automatio"
    name = "AutomatioSearch"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Automatio API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        MessageTextInput(
            name="query",
            display_name="Search Query",
            info="The words to search the web for.",
            required=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="country",
            display_name="Country",
            info="A two-letter country code, such as us or de, for results from one country.",
            advanced=True,
        ),
        MessageTextInput(
            name="language",
            display_name="Language",
            info="A two-letter language code, such as en or es, for results in one language.",
            advanced=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for Automatio to answer.",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Results", name="results", method="search"),
    ]

    async def _result_rows(self) -> list[Data]:
        """Return one ``Data`` per result; the description is the ``text``."""
        try:
            query = str(self.query or "").strip()
            if not query:
                msg = "Enter a search query."
                raise AutomatioAPIError(msg)
            optional = {
                "country": str(self.country or "").strip().lower(),
                "language": str(self.language or "").strip().lower(),
            }
            data = await automatio_tool(
                "web_search",
                {"query": query, **{name: value for name, value in optional.items() if value}},
                api_key=self.api_key,
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
            )
            results = data.get("results")
            if not isinstance(results, list):
                msg = "Automatio returned an answer without a list of results."
                raise AutomatioAPIError(msg)
        except AutomatioAPIError as exc:
            await logger.aerror(str(exc))
            self.status = str(exc)
            return [Data(data={"error": str(exc), "text": str(exc)})]

        return [
            Data(
                data={
                    "title": result.get("title") or "",
                    "url": result.get("url") or "",
                    "date": result.get("date") or "",
                    "text": result.get("description") or result.get("title") or "",
                },
            )
            for result in results
            if isinstance(result, dict)
        ]

    async def search(self) -> DataFrame:
        """Return the results as a table with one row per result."""
        data = await self._result_rows()
        self.status = data
        return DataFrame(data)
