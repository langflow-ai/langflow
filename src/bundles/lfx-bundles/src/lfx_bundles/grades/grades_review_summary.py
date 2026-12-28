"""Review totals of one business for a period, from Grades.com."""

from __future__ import annotations

from datetime import date, timedelta

from lfx.custom.custom_component.component import Component
from lfx.io import FloatInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data

from lfx_bundles.grades.grades_common import (
    API_KEY_INFO,
    BUSINESS_ID_INFO,
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    GradesAPIError,
    as_object,
    date_param,
    grades_call,
    uuid_param,
)

DEFAULT_PERIOD_DAYS = 30
MAX_PERIOD_DAYS = 366


class GradesReviewSummaryComponent(Component):
    """Return the review totals of one business for a period of up to 366 days."""

    display_name = "Grades.com Review Summary"
    description = (
        "Get the review totals of one business in Grades.com for a period of up to 366 days: number of "
        "reviews, average rating, count per star and per review site, and reviews without a reply. Read-only."
    )
    documentation = DOCUMENTATION_URL
    icon = "Star"
    name = "GradesReviewSummary"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Grades.com API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        MessageTextInput(
            name="business_id",
            display_name="Business ID",
            info=BUSINESS_ID_INFO,
            required=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="from_date",
            display_name="From Date",
            info=(
                f"First day of the period, such as 2026-12-01. "
                f"Empty: the {DEFAULT_PERIOD_DAYS} days ending on To Date, inclusive."
            ),
            tool_mode=True,
        ),
        MessageTextInput(
            name="to_date",
            display_name="To Date",
            info="Last day of the period (included), such as 2026-12-31. Empty: today.",
            tool_mode=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for Grades.com to answer.",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Summary", name="summary", method="review_summary"),
    ]

    async def review_summary(self) -> Data:
        """Return the totals as data, with a one-line summary as ``text``."""
        try:
            business = uuid_param(self.business_id, "Business ID")
            last = date_param(self.to_date, "To Date") or date.today().isoformat()  # noqa: DTZ011
            first = (
                date_param(self.from_date, "From Date")
                or (date.fromisoformat(last) - timedelta(days=DEFAULT_PERIOD_DAYS - 1)).isoformat()
            )
            if first > last:
                msg = "From Date must be on or before To Date."
                raise GradesAPIError(msg)
            if (date.fromisoformat(last) - date.fromisoformat(first)).days + 1 > MAX_PERIOD_DAYS:
                msg = f"The period can be at most {MAX_PERIOD_DAYS} days."
                raise GradesAPIError(msg)
            result = await grades_call(
                "GET",
                f"/companies/{business}/stats/period",
                api_key=self.api_key,
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
                params={"from": first, "to": last},
            )
        except GradesAPIError as exc:
            await logger.aerror(str(exc))
            self.status = str(exc)
            return Data(data={"error": str(exc), "text": str(exc)})

        stats = as_object(result.get("data"))
        average = stats.get("average_rating")
        line = f"{stats.get('total', 0)} reviews from {first} to {last}"
        if average is not None:
            line += f", average rating {average}"
        if stats.get("unanswered") is not None:
            line += f", {stats.get('unanswered')} without a reply"
        summary = Data(data={**stats, "from": first, "to": last, "text": line + "."})
        self.status = summary
        return summary
