"""Get daily LinkedIn account analytics from Taplio."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import MessageTextInput, Output
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame

from lfx_bundles.taplio.taplio_common import (
    DOCUMENTATION_URL,
    TaplioAPIError,
    api_key_input,
    envelope_object,
    error_frame,
    taplio_request,
    text_value,
    timeout_input,
)


class TaplioAccountAnalyticsComponent(Component):
    """Return one row per day with the account's LinkedIn metrics."""

    display_name = "Taplio Account Analytics"
    description = (
        "Get the user's daily LinkedIn account analytics from Taplio: impressions, likes, comments, shares, "
        "followers, connections and profile views. Defaults to the last 30 days."
    )
    documentation = DOCUMENTATION_URL
    icon = "Taplio"
    name = "TaplioAccountAnalytics"

    inputs = [
        api_key_input(),
        MessageTextInput(
            name="date_from",
            display_name="From",
            info="Optional. Start date (YYYY-MM-DD). Defaults to 30 days ago.",
            tool_mode=True,
        ),
        MessageTextInput(
            name="date_to",
            display_name="To",
            info="Optional. End date (YYYY-MM-DD). Defaults to today.",
            tool_mode=True,
        ),
        timeout_input(),
    ]

    outputs = [
        Output(display_name="Daily Metrics", name="daily_metrics", method="get_account_analytics"),
    ]

    async def get_account_analytics(self) -> DataFrame:
        """Return one row per day: ``date`` and one column per metric."""
        try:
            overview = envelope_object(
                await taplio_request(
                    "GET",
                    "/analytics/overview",
                    api_key=self.api_key,
                    timeout=self.timeout,
                    # Only the date part is accepted.
                    params={"from": text_value(self.date_from)[:10], "to": text_value(self.date_to)[:10]},
                )
            )
            series = overview.get("series")
            if not isinstance(series, list):
                msg = "Taplio API returned analytics without a daily series."
                raise TaplioAPIError(msg)
        except TaplioAPIError as exc:
            return await error_frame(self, exc)

        rows = []
        for point in series:
            if not isinstance(point, dict):
                continue
            metrics = point.get("metrics") if isinstance(point.get("metrics"), dict) else {}
            rows.append(Data(data={"date": point.get("bucket"), **metrics}))
        self.status = rows
        return DataFrame(rows)
