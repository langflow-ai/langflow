"""List the businesses a Grades.com API key can reach."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import FloatInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame

from lfx_bundles.grades.grades_common import (
    API_KEY_INFO,
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    GradesAPIError,
    as_object,
    grades_call,
)


class GradesBusinessesComponent(Component):
    """Return the businesses (locations) of the Grades.com account, with the ID the others need."""

    display_name = "Grades.com Businesses"
    description = (
        "List the businesses (locations) your Grades.com API key can reach, with the ID that the other "
        "Grades.com review components need. Read-only."
    )
    documentation = DOCUMENTATION_URL
    icon = "Star"
    name = "GradesBusinesses"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Grades.com API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        MessageTextInput(
            name="name_contains",
            display_name="Name Contains",
            info="Only return businesses whose name, location or city contains this text. Leave empty for all.",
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
        Output(display_name="Businesses", name="businesses", method="list_businesses"),
    ]

    async def _businesses(self) -> list[Data]:
        try:
            result = await grades_call(
                "GET",
                "/companies",
                api_key=self.api_key,
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
            )
        except GradesAPIError as exc:
            await logger.aerror(str(exc))
            self.status = str(exc)
            return [Data(data={"error": str(exc), "text": str(exc)})]

        needle = str(self.name_contains or "").strip().lower()
        rows: list[Data] = []
        for row in result.get("data") or []:
            if not isinstance(row, dict):
                continue
            address = as_object(row.get("address"))
            business = {
                "id": row.get("uuid"),
                "name": row.get("name") or "",
                "location": row.get("location_nickname") or "",
                "city": address.get("city") or "",
                "website": row.get("website") or "",
            }
            label = " ".join(str(business[key]) for key in ("name", "location", "city")).lower()
            if needle and needle not in label:
                continue
            place = ", ".join(str(part) for part in (business["location"], business["city"]) if part)
            business["text"] = f"{business['name']} ({place})" if place else str(business["name"])
            rows.append(Data(data=business))
        return rows

    async def list_businesses(self) -> DataFrame:
        """Return the businesses as a table with one row per business."""
        data = await self._businesses()
        self.status = data
        return DataFrame(data)
