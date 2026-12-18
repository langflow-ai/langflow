"""Search the web with TinyFish."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import FloatInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame

from lfx_bundles.tinyfish.tinyfish_common import (
    API_KEY_INFO,
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    SEARCH_URL,
    TinyFishAPIError,
    tinyfish_request,
)

_OPTIONAL_FILTERS = ("location", "language", "include_domains", "exclude_domains")


def _domains(value: str) -> str:
    """Normalize a comma or newline separated domain list into the comma form the API takes."""
    parts = [part.strip() for part in value.replace("\n", ",").split(",")]
    return ",".join(part for part in parts if part)


class TinyFishSearchComponent(Component):
    """Run a TinyFish web search and return one row per result."""

    display_name = "TinyFish Search"
    description = "Search the web with TinyFish and return ranked results with title, URL, snippet and date."
    documentation = DOCUMENTATION_URL
    icon = "TinyFish"
    name = "TinyFishSearch"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="TinyFish API Key",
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
        MessageTextInput(
            name="location",
            display_name="Location",
            info="Country code for localized results, such as US or FR.",
            advanced=True,
        ),
        MessageTextInput(
            name="language",
            display_name="Language",
            info="Language code for results, such as en or fr.",
            advanced=True,
        ),
        MessageTextInput(
            name="include_domains",
            display_name="Include Domains",
            info="Only return results from these domains, separated by commas, such as docs.python.org.",
            advanced=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="exclude_domains",
            display_name="Exclude Domains",
            info="Leave out results from these domains, separated by commas.",
            advanced=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for TinyFish to answer.",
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

        params: dict[str, str] = {"query": query}
        for field in _OPTIONAL_FILTERS:
            value = str(getattr(self, field, None) or "").strip()
            if field.endswith("_domains"):
                value = _domains(value)
            if value:
                params[field] = value

        try:
            body = tinyfish_request(
                "GET",
                SEARCH_URL,
                api_key=self.api_key,
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
                params=params,
            )
            results = body.get("results")
            if not isinstance(results, list):
                msg = "TinyFish API returned a search response without a results list."
                raise TinyFishAPIError(msg)
        except TinyFishAPIError as exc:
            logger.error(str(exc))
            self.status = str(exc)
            return [Data(text=str(exc), data={"error": str(exc)})]

        data = [
            Data(text=str(item.get("snippet") or item.get("title") or ""), data=item)
            for item in results
            if isinstance(item, dict)
        ]
        self.status = data
        return data

    def search_dataframe(self) -> DataFrame:
        return DataFrame(self.search())
