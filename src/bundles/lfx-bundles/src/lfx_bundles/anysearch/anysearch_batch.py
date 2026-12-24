from __future__ import annotations

import pandas as pd
from lfx.custom.custom_component.component import Component
from lfx.inputs.inputs import IntInput, MultilineInput, SecretStrInput
from lfx.io import Output
from lfx.schema.dataframe import DataFrame

from lfx_bundles.anysearch.anysearch_client import (
    DEFAULT_MAX_RESULTS,
    DEFAULT_TIMEOUT,
    MAX_BATCH_SIZE,
    batch_search,
)

BATCH_COLUMNS = ["query", "title", "url", "snippet", "content", "request_id", "error"]


class AnySearchBatchSearchComponent(Component):
    """Run 1-5 AnySearch queries in parallel on the client.

    AnySearch has no server-side batch endpoint; each query is a separate
    ``POST /v1/search`` call. A failed query produces an error row and never
    discards the results of the other queries.
    """

    display_name = "AnySearch Batch Search"
    description = "Run 1-5 AnySearch queries in parallel and combine the results."
    documentation = "https://anysearch.com"
    icon = "search"
    name = "AnySearchBatchSearch"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="AnySearch API Key",
            info=(
                "Optional. Leave empty to use anonymous access; also reads ANYSEARCH_API_KEY. "
                "When set, sent as Authorization: Bearer <key>."
            ),
            required=False,
        ),
        MultilineInput(
            name="queries",
            display_name="Queries",
            info=f"One query per line (or a JSON array). Up to {MAX_BATCH_SIZE} queries are sent in parallel.",
            required=True,
            tool_mode=True,
        ),
        IntInput(
            name="max_results",
            display_name="Max Results per Query",
            info="Number of results to return per query (1-10, default 10).",
            value=DEFAULT_MAX_RESULTS,
            required=False,
        ),
        IntInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="Per-request timeout in seconds.",
            value=int(DEFAULT_TIMEOUT),
            required=False,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Results", name="results", method="perform_batch_search"),
    ]

    def _timeout(self) -> float:
        try:
            return float(getattr(self, "timeout", DEFAULT_TIMEOUT) or DEFAULT_TIMEOUT)
        except (TypeError, ValueError):
            return DEFAULT_TIMEOUT

    async def perform_batch_search(self) -> DataFrame:
        outcomes = await batch_search(
            getattr(self, "queries", ""),
            max_results=getattr(self, "max_results", DEFAULT_MAX_RESULTS),
            api_key=getattr(self, "api_key", ""),
            timeout=self._timeout(),
        )
        rows: list[dict[str, str]] = []
        failed = 0
        result_count = 0
        for outcome in outcomes:
            query = outcome["query"]
            request_id = outcome.get("request_id") or ""
            if outcome.get("error"):
                failed += 1
                rows.append(
                    {
                        "query": query,
                        "title": "",
                        "url": "",
                        "snippet": "",
                        "content": "",
                        "request_id": request_id,
                        "error": outcome["error"],
                    }
                )
                continue
            for result in outcome.get("results") or []:
                result_count += 1
                rows.append(
                    {
                        "query": query,
                        "title": result.get("title", ""),
                        "url": result.get("url", ""),
                        "snippet": result.get("snippet", ""),
                        "content": result.get("content", ""),
                        "request_id": request_id,
                        "error": "",
                    }
                )
        summary = (
            f"AnySearch batch: {len(outcomes)} queries, {result_count} result(s), {failed} failed "
            f"(request_ids={','.join(filter(None, (o.get('request_id') for o in outcomes))) or 'n/a'})"
        )
        self.status = summary
        return DataFrame(pd.DataFrame(rows, columns=pd.Index(BATCH_COLUMNS)))
