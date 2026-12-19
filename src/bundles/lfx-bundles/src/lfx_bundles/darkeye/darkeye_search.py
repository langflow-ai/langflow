"""Search an email address or a domain in the DarkEye products."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import DropdownInput, FloatInput, IntInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame

from lfx_bundles.darkeye.darkeye_common import (
    DEFAULT_MAX_RECORDS,
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    MAX_RECORDS_LIMIT,
    PROVIDER,
    SEARCH_TYPES,
    darkeye_search,
    usable_key,
)


class DarkEyeSearchComponent(Component):
    """Look up one email address or domain in HaveIBeenRansom and Breach House and return one row per record."""

    display_name = "DarkEye Search"
    description = (
        "Search an email address or a domain in HaveIBeenRansom and Breach House "
        "for ransomware leaks, data breaches, leaks and stealer logs."
    )
    documentation = DOCUMENTATION_URL
    icon = "DarkEye"
    name = "DarkEyeSearch"

    inputs = [
        SecretStrInput(
            name="hibr_api_key",
            display_name="HaveIBeenRansom API Key",
            info="Optional. Leave it empty to skip HaveIBeenRansom. Set at least one of the two keys.",
            required=False,
        ),
        SecretStrInput(
            name="breach_house_api_key",
            display_name="Breach House API Key",
            info="Optional. Leave it empty to skip Breach House. Set at least one of the two keys.",
            required=False,
        ),
        DropdownInput(
            name="search_type",
            display_name="Search Type",
            info="Whether the query is an email address or a domain.",
            options=SEARCH_TYPES,
            value="email",
            tool_mode=True,
        ),
        MessageTextInput(
            name="query",
            display_name="Email or Domain",
            info="The email address or domain to search, such as name@example.com or example.com.",
            required=True,
            tool_mode=True,
        ),
        IntInput(
            name="max_records",
            display_name="Max Records",
            info=f"The maximum number of records to return for each product, from 1 to {MAX_RECORDS_LIMIT}.",
            value=DEFAULT_MAX_RECORDS,
            advanced=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for each product to answer.",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Table", name="dataframe", method="search_dataframe"),
    ]

    def _error(self, message: str) -> list[Data]:
        self.status = message
        return [Data(data={"text": message, "provider": PROVIDER, "error": message})]

    def search(self) -> list[Data]:
        """Return one ``Data`` per record, plus one error row for each product that failed."""
        if not usable_key(self.hibr_api_key) and not usable_key(self.breach_house_api_key):
            return self._error("Enter a HaveIBeenRansom API key, a Breach House API key, or both.")

        max_records = min(max(int(self.max_records or 1), 1), MAX_RECORDS_LIMIT)
        try:
            result = darkeye_search(
                str(self.query or ""),
                str(self.search_type or "email"),
                hibr_api_key=self.hibr_api_key,
                breach_house_api_key=self.breach_house_api_key,
                max_records=max_records,
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
            )
        except ValueError as exc:
            return self._error(str(exc))

        errors = [f"{product}: {message}" for product, message in result.errors]
        for error in errors:
            logger.warning(f"DarkEye lookup failed for {error}")
        if not result.products:
            return self._error("Every DarkEye product with a key failed. " + "; ".join(errors))

        data = []
        for record in result.records:
            label = record["title"] or record["website"] or record["id"]
            data.append(Data(data={"text": f"{record['product']} ({record['category']}): {label}", **record}))
        data.extend(
            Data(
                data={
                    "text": f"{product} failed: {message}",
                    "provider": PROVIDER,
                    "product": product,
                    "error": message,
                }
            )
            for product, message in result.errors
        )
        count = len(result.records)
        noun = "record" if count == 1 else "records"
        summary = f"{count} {noun} for {result.query} from {', '.join(result.products)}"
        if result.truncated:
            summary += " (more records may exist)"
        if errors:
            summary += ". Failed: " + "; ".join(errors)
        self.status = summary
        return data

    def search_dataframe(self) -> DataFrame:
        return DataFrame(self.search())
