"""Public job snapshots for Langflow."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import BoolInput, DataInput, MessageTextInput, Output
from lfx.schema.data import Data

from lfx_bundles.tensorust.public_research import browser_url, lookup, public_term, schedule_metadata


class TensorustLinkedInJobsComponent(Component):
    display_name = "LinkedIn Public Jobs"
    description = "Send one job search and market to Tensorust. Return up to ten public listings and coverage warnings."
    documentation = "https://docs.langflow.org/bundles-tensorust"
    icon = "Briefcase"
    name = "TensorustLinkedInJobs"

    inputs = [
        DataInput(
            name="schedule_event",
            display_name="Schedule Event",
            info="Connect the Schedule trigger's Event output to record the run ID and scheduled time locally.",
            required=False,
        ),
        MessageTextInput(name="keywords", display_name="Keywords", required=True, tool_mode=True),
        MessageTextInput(
            name="location",
            display_name="Market",
            required=True,
            info="Use a city or region, never a home address.",
            tool_mode=True,
        ),
        BoolInput(
            name="include_link",
            display_name="Include Browser Link",
            value=False,
            advanced=True,
            info="Add a link containing the search terms. Opens only when clicked. Browser comparisons require a pass.",
        ),
    ]
    outputs = [Output(name="snapshot", display_name="Snapshot", method="get_snapshot")]

    async def get_snapshot(self) -> Data:
        """Retain source warnings alongside stable IDs for downstream deduplication."""
        query = {"keywords": public_term(self.keywords, "keywords"), "location": public_term(self.location, "market")}
        result = await lookup("linkedin-jobs", {"source": "public", "queries": [query], "paid": False})
        rows, warnings = result.get("jobs"), result.get("warnings")
        if (
            not isinstance(rows, list)
            or not all(isinstance(row, dict) and row.get("jobId") for row in rows)
            or not isinstance(warnings, list)
            or not isinstance(result.get("asOf"), str)
        ):
            msg = "Tensorust returned an invalid job snapshot."
            raise ValueError(msg)
        count = sum(bool(row.get("salary")) for row in rows)
        self.status = f"{len(rows)} listings, {count} with salary text, {len(warnings)} warnings"
        snapshot = {
            **schedule_metadata(self.schedule_event),
            "observed_at": result["asOf"],
            "jobs": rows,
            "warnings": warnings,
            "returned_count": len(rows),
            "salary_disclosures": count,
        }
        if self.include_link:
            snapshot["browser_url"] = browser_url("linkedin-jobs", **query)
        return Data(data={**snapshot, "text": self.status})
