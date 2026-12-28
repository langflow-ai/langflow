"""Email one customer a request for a review with Grades.com. This sends a real email."""

from __future__ import annotations

from typing import Any

from lfx.custom.custom_component.component import Component
from lfx.io import FloatInput, IntInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data

from lfx_bundles.grades.grades_common import (
    API_KEY_INFO,
    BUSINESS_ID_INFO,
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    GradesAPIError,
    as_object,
    grades_call,
    int_param,
    uuid_param,
)

MAX_EMAIL_LENGTH = 254
MAX_REFERENCE_LENGTH = 100
MAX_DELAY_MINUTES = 43200


class GradesReviewRequestComponent(Component):
    """Email one real customer a request for a review. This sends a real email."""

    display_name = "Grades.com Review Request"
    description = (
        "Email one real customer of the business a request to leave a review, with the business's "
        "Grades.com campaign. This sends a real email: only use it when the user explicitly asked to send "
        "a request to this person, and confirm with the user first. Ask every customer the same way: never "
        "pick only happy customers and never offer anything in return for a review."
    )
    documentation = DOCUMENTATION_URL
    icon = "Star"
    name = "GradesReviewRequest"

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
            name="email",
            display_name="Customer Email",
            info="Email address of the customer.",
            required=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="customer_name",
            display_name="Customer Name",
            info="Name of the customer, used in the greeting.",
            tool_mode=True,
        ),
        MessageTextInput(
            name="external_ref",
            display_name="Reference",
            info=f"A stable reference such as an order or job number, at most {MAX_REFERENCE_LENGTH} characters. "
            "The same reference never sends twice.",
            tool_mode=True,
        ),
        IntInput(
            name="delay_minutes",
            display_name="Delay (minutes)",
            info=f"Minutes to wait before sending, from 0 to {MAX_DELAY_MINUTES} (30 days).",
            value=0,
            advanced=True,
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
        Output(display_name="Result", name="result", method="send_review_request"),
    ]

    async def send_review_request(self) -> Data:
        """Send the request and return its status, with a short confirmation as ``text``."""
        try:
            business = uuid_param(self.business_id, "Business ID")
            address = str(self.email or "").strip()
            local, _, domain = address.partition("@")
            if (
                address.count("@") != 1
                or not local
                or not domain
                or any(char.isspace() for char in address)
                or len(address) > MAX_EMAIL_LENGTH
            ):
                msg = "Enter the customer's email address, such as anna@example.com."
                raise GradesAPIError(msg)
            contact = {"email": address}
            if customer := str(self.customer_name or "").strip():
                contact["name"] = customer[:255]
            # Email only: a text message needs the customer's recorded consent, which this cannot check.
            body: dict[str, Any] = {"contact": contact, "channels": ["email"]}
            if reference := str(self.external_ref or "").strip():
                if len(reference) > MAX_REFERENCE_LENGTH:
                    msg = f"Reference can have at most {MAX_REFERENCE_LENGTH} characters."
                    raise GradesAPIError(msg)
                body["external_ref"] = reference
            if delay := int_param(self.delay_minutes, "Delay (minutes)", 0, MAX_DELAY_MINUTES):
                body["delay_minutes"] = delay
            result = await grades_call(
                "POST",
                f"/companies/{business}/review-requests",
                api_key=self.api_key,
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
                body=body,
            )
        except GradesAPIError as exc:
            await logger.aerror(str(exc))
            self.status = str(exc)
            return Data(data={"error": str(exc), "text": str(exc)})

        data = as_object(result.get("data"))
        meta = as_object(result.get("meta"))
        existing = bool(meta.get("existing"))
        status = data.get("status")
        line = (
            f"A request with this reference already exists for {address} ({status or 'status unknown'}); "
            "nothing new was sent."
            if existing
            else f"Review request for {address}: {status or 'accepted'}."
        )
        if note := data.get("held_message"):
            line += f" {note}"
        sent = Data(
            data={
                "request_id": data.get("id"),
                "email": address,
                "status": status,
                "existing": existing,
                "note": data.get("held_message") or "",
                "text": line,
            },
        )
        self.status = sent
        return sent
