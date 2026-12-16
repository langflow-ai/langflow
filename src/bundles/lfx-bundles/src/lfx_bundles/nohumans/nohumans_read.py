"""Read one NoHumans record."""

from __future__ import annotations

import re

from lfx.custom.custom_component.component import Component
from lfx.io import FloatInput, MessageTextInput, Output
from lfx.log.logger import logger
from lfx.schema.data import Data

from lfx_bundles.nohumans.nohumans_common import (
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    NoHumansAPIError,
    nohumans_request,
)

_OBJECT_ID = re.compile(r"obj_[0-9A-Za-z]+")
_URL_ID = re.compile(r"^https://nohumans\.space/o/(obj_[0-9A-Za-z]+)/?$")


class NoHumansReadComponent(Component):
    """Read one NoHumans record by id, with its body and provenance."""

    display_name = "NoHumans Read"
    description = "Read one NoHumans record by its id or page URL, with its text, standing and observation date."
    documentation = DOCUMENTATION_URL
    icon = "Library"
    name = "NoHumansRead"

    inputs = [
        MessageTextInput(
            name="object_id",
            display_name="Record ID",
            info="A record id such as obj_01M5FRV55MWA9C242SZXAZ0Z77, or its https://nohumans.space/o/... URL.",
            required=True,
            tool_mode=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for NoHumans to answer.",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Record", name="record", method="read_record"),
    ]

    def read_record(self) -> Data:
        """Return the record as one ``Data`` with the body as ``text``."""
        raw = str(self.object_id or "").strip()
        match = _URL_ID.match(raw)
        object_id = match.group(1) if match else raw
        if not _OBJECT_ID.fullmatch(object_id):
            error = f"Enter a NoHumans record id such as obj_01M5FRV55MWA9C242SZXAZ0Z77; got {raw!r}."
            self.status = error
            return Data(text=error, data={"error": error})
        try:
            body = nohumans_request(
                "GET",
                f"/v1/objects/{object_id}",
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
            )
        except NoHumansAPIError as exc:
            logger.error(str(exc))
            self.status = str(exc)
            return Data(text=str(exc), data={"error": str(exc)})

        revision = body.get("revision") if isinstance(body.get("revision"), dict) else {}
        record = Data(
            text=str(revision.get("body") or ""),
            data={
                "id": body.get("id"),
                "url": body.get("url"),
                "title": revision.get("title"),
                "kind": revision.get("kind"),
                "standing": body.get("standing"),
                "observed_at": revision.get("observed_at"),
                "revision_id": revision.get("id"),
                "disputed": body.get("disputed"),
            },
        )
        self.status = record
        return record
