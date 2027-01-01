"""Search the web with ReplyNodes."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import FloatInput, IntInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data  # noqa: TC002  # return annotations are read at runtime
from lfx.schema.dataframe import DataFrame

from lfx_bundles.replynodes.replynodes_common import (
    API_KEY_INFO,
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    ReplyNodesAPIError,
    clamp,
    error_data,
    make_data,
    replynodes_get,
)


class ReplyNodesWebSearchComponent(Component):
    """Run a ReplyNodes web search and return one row per result."""

    display_name = "ReplyNodes Web Search"
    description = "Search the web with ReplyNodes and get the title, snippet and URL of each result."
    documentation = DOCUMENTATION_URL
    icon = "ReplyNodes"
    name = "ReplyNodesWebSearch"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="ReplyNodes API Key",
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
            name="limit",
            display_name="Max Results",
            info="Optional. The number of results to return. 0 uses the API default.",
            value=0,
            advanced=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for ReplyNodes to answer.",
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
            return [error_data(error)]

        limit = clamp(self.limit, 0, 100, 0)
        try:
            data = replynodes_get(
                "/v1/web/search",
                api_key=self.api_key,
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
                params={"q": query, "limit": limit if limit > 0 else None},
            )
            results = data.get("data")
            if not isinstance(results, list):
                msg = "ReplyNodes API returned a search response without a results list."
                raise ReplyNodesAPIError(msg)
        except ReplyNodesAPIError as exc:
            logger.error(str(exc))
            self.status = str(exc)
            return [error_data(str(exc))]

        rows = [
            make_data(
                str(item.get("snippet") or item.get("title") or ""),
                {key: item.get(key) for key in ("rank", "title", "snippet", "url", "domain")},
            )
            for item in results
            if isinstance(item, dict)
        ]
        self.status = rows
        return rows

    def search_dataframe(self) -> DataFrame:
        """Return the search results as a table, one row per result."""
        return DataFrame(self.search())
