"""Search recent news with NestDaddy."""

from __future__ import annotations

import re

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

MAX_DAYS = 120
DEFAULT_DAYS = 30
RESULT_FIELDS = ("title", "url", "description", "source_domain", "published_timestamp", "country", "category")
_COUNTRY_CODE = re.compile(r"^[A-Za-z]{2}$")


class NestDaddyNewsSearchComponent(Component):
    """Search recent news articles with NestDaddy and return one row per article."""

    display_name = "NestDaddy News Search"
    description = "Search recent news with NestDaddy, with optional country and date filters."
    documentation = DOCUMENTATION_URL
    icon = "Bird"
    name = "NestDaddyNewsSearch"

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
            info="Keywords to search news for, such as a company, person, place or topic.",
            required=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="country",
            display_name="Country",
            info="Optional two-letter country code, such as US, GB, IN or SG.",
            advanced=True,
            tool_mode=True,
        ),
        IntInput(
            name="days",
            display_name="Days",
            info=f"Only return news from the last N days, from 1 to {MAX_DAYS}.",
            value=DEFAULT_DAYS,
            advanced=True,
        ),
        IntInput(
            name="max_results",
            display_name="Max Results",
            info=f"The number of articles to return, from 1 to {MAX_RESULTS_LIMIT}.",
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

    def _error(self, message: str) -> list[Data]:
        self.status = message
        return [Data(text=message, data={"error": message})]

    def search(self) -> list[Data]:
        """Return one ``Data`` per article, with the description as ``text``."""
        query = str(self.query or "").strip()
        if not query:
            return self._error("Enter a search query.")

        country = str(self.country or "").strip()
        if country and not _COUNTRY_CODE.match(country):
            return self._error("Country must be a two-letter code, such as US or GB.")

        try:
            days = int(self.days or DEFAULT_DAYS)
        except (TypeError, ValueError):
            days = DEFAULT_DAYS
        params = {
            "q": query,
            "country": country.upper(),
            "days": min(max(days, 1), MAX_DAYS),
            "limit": clamp_results(self.max_results),
        }

        try:
            body = nestdaddy_get(
                "/api/v1/news/search",
                api_key=self.api_key,
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
                params=params,
            )
        except NestDaddyAPIError as exc:
            logger.error(str(exc))
            return self._error(str(exc))

        data = []
        for item in body["results"]:
            if not isinstance(item, dict):
                continue
            row = {field: item.get(field) for field in RESULT_FIELDS if item.get(field) not in (None, "")}
            data.append(Data(text=str(row.get("description") or row.get("title") or ""), data=row))
        self.status = data
        return data

    def search_dataframe(self) -> DataFrame:
        return DataFrame(self.search())
