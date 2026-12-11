"""Search Google with Suprsonic: the web, News, Scholar, Shopping, Maps places and their reviews."""

from __future__ import annotations

from typing import Any

from lfx.custom.custom_component.component import Component
from lfx.io import DropdownInput, FloatInput, IntInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame

from lfx_bundles.suprsonic.suprsonic_common import (
    API_KEY_INFO,
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    SuprsonicAPIError,
    suprsonic_request,
)

MODES = ["serp", "ai", "deep"]
VERTICALS = ["web", "news", "scholar", "shopping", "maps", "reviews"]
MAX_RESULTS_LIMIT = 10


class SuprsonicSearchComponent(Component):
    """Run a Suprsonic search and return Google's results as a table, plus the written answer in AI modes."""

    display_name = "Suprsonic Search"
    description = (
        "Search Google with Suprsonic: web, News, Scholar, Shopping, Maps places and their reviews, "
        "or an AI answer with citations."
    )
    documentation = f"{DOCUMENTATION_URL}#search"
    icon = "Zap"
    name = "SuprsonicSearch"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Suprsonic API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        MessageTextInput(
            name="query",
            display_name="Search Query",
            info=(
                "What to search for. With the Place Reviews vertical, the place's data_id or place_id "
                "as a Maps search returns them."
            ),
            required=True,
            tool_mode=True,
        ),
        DropdownInput(
            name="mode",
            display_name="Mode",
            info="serp: Google's results page. ai: a written answer with the pages it cites. deep: both.",
            options=MODES,
            value="serp",
            tool_mode=True,
        ),
        DropdownInput(
            name="vertical",
            display_name="Vertical",
            info=(
                "Which Google results to read (serp and deep modes): web, News, Scholar papers, Shopping products, "
                "Maps places (20 a page) or one place's reviews (20 a page)."
            ),
            options=VERTICALS,
            value="web",
            tool_mode=True,
        ),
        IntInput(
            name="num_results",
            display_name="Max Results",
            info=f"Organic results to return, from 1 to {MAX_RESULTS_LIMIT}. Maps and reviews return a page of 20.",
            value=10,
            advanced=True,
        ),
        MessageTextInput(
            name="country",
            display_name="Country",
            info="Two-letter country code of the Google results, such as us, gb or de.",
            value="us",
            advanced=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for Suprsonic to answer.",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Results", name="results", method="search_results", group_outputs=True),
        Output(display_name="Answer", name="answer", method="search_answer", group_outputs=True),
    ]

    def _pre_run_setup(self) -> None:
        """Drop the answer kept from an earlier run, so every run searches again."""
        self._search_key = None

    def _search(self) -> dict[str, Any]:
        """Search once per run; both outputs read the same answer."""
        query = str(self.query or "").strip()
        if not query:
            msg = "Enter a search query."
            raise SuprsonicAPIError(msg)
        mode = str(self.mode or "serp").strip().lower()
        vertical = str(self.vertical or "web").strip().lower()
        if mode not in MODES:
            msg = f"Choose a mode from: {', '.join(MODES)}; got {mode!r}."
            raise SuprsonicAPIError(msg)
        if vertical not in VERTICALS:
            msg = f"Choose a vertical from: {', '.join(VERTICALS)}; got {vertical!r}."
            raise SuprsonicAPIError(msg)
        if vertical != "web" and mode == "ai":
            # The ai mode answers from the web only; Google's other verticals come with serp.
            mode = "serp"
        num_results = min(max(int(self.num_results or 1), 1), MAX_RESULTS_LIMIT)
        country = str(self.country or "").strip().lower()
        key = (query, mode, vertical, num_results, country)
        if getattr(self, "_search_key", None) == key:
            return self._answer
        answer = suprsonic_request(
            "/v1/search",
            api_key=self.api_key,
            timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
            json={"query": query, "mode": mode, "vertical": vertical, "num_results": num_results, "country": country},
        )
        self._answer = answer
        self._search_key = key
        return answer

    def search_results(self) -> DataFrame:
        """Return one row per result, with its snippet (or title) as ``text``."""
        try:
            answer = self._search()
        except SuprsonicAPIError as exc:
            logger.error(str(exc))
            self.status = str(exc)
            return DataFrame([Data(text=str(exc), data={"error": str(exc)})])
        rows = [
            Data(
                text=str(item.get("snippet") or item.get("title") or ""),
                data={name: value for name, value in item.items() if value is not None},
            )
            for item in answer.get("organic_results") or []
            if isinstance(item, dict)
        ]
        self.status = rows
        return DataFrame(rows)

    def search_answer(self) -> Data:
        """Return the written answer and its citations (ai and deep modes), with the rest of the answer as data."""
        try:
            answer = self._search()
        except SuprsonicAPIError as exc:
            self.status = str(exc)
            return Data(text=str(exc), data={"error": str(exc)})
        extras = {name: value for name, value in answer.items() if name != "organic_results" and value is not None}
        result = Data(text=str(answer.get("answer") or ""), data=extras)
        self.status = result
        return result
