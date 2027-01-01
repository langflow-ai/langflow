"""Search companies by keyword with ReplyNodes."""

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
    error_data,
    make_data,
    replynodes_get,
    split_list,
)

_ROW_FIELDS = ("name", "domain", "description", "industries", "headquarters", "employees", "funding")


class ReplyNodesCompanySearchComponent(Component):
    """Search companies by keyword and return one row per company."""

    display_name = "ReplyNodes Company Search"
    description = "Search companies by keyword with ReplyNodes."
    documentation = DOCUMENTATION_URL
    icon = "ReplyNodes"
    name = "ReplyNodesCompanySearch"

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
            info="The keyword or company name to search for.",
            required=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="countries",
            display_name="Countries",
            info="Optional. Only return companies in these countries, comma-separated, such as US,GB.",
            advanced=True,
            tool_mode=True,
        ),
        IntInput(
            name="employees_min",
            display_name="Min Employees",
            info="Optional. Only return companies with at least this many employees. 0 means no minimum.",
            value=0,
            advanced=True,
            tool_mode=True,
        ),
        IntInput(
            name="employees_max",
            display_name="Max Employees",
            info="Optional. Only return companies with at most this many employees. 0 means no maximum.",
            value=0,
            advanced=True,
            tool_mode=True,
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
        """Return one ``Data`` per company, with the description as ``text``."""
        query = str(self.query or "").strip()
        if not query:
            error = "Enter a search query."
            self.status = error
            return [error_data(error)]

        employees_min = int(self.employees_min or 0)
        employees_max = int(self.employees_max or 0)
        try:
            data = replynodes_get(
                "/v1/company/search",
                api_key=self.api_key,
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
                params={
                    "query": query,
                    "countries": ",".join(split_list(self.countries)),
                    "employees_min": employees_min if employees_min > 0 else None,
                    "employees_max": employees_max if employees_max > 0 else None,
                },
            )
            results = data.get("results")
            if not isinstance(results, list):
                msg = "ReplyNodes API returned a company search response without a results list."
                raise ReplyNodesAPIError(msg)
        except ReplyNodesAPIError as exc:
            logger.error(str(exc))
            self.status = str(exc)
            return [error_data(str(exc))]

        rows = [
            make_data(
                str(item.get("description") or item.get("name") or ""),
                {key: item.get(key) for key in _ROW_FIELDS},
            )
            for item in results
            if isinstance(item, dict)
        ]
        self.status = rows
        return rows

    def search_dataframe(self) -> DataFrame:
        """Return the companies as a table, one row per company."""
        return DataFrame(self.search())
