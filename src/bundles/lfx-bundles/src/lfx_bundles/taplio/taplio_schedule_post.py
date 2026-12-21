"""Schedule a Taplio post draft for publication on LinkedIn."""

from __future__ import annotations

from datetime import datetime

from lfx.custom.custom_component.component import Component
from lfx.io import MessageTextInput, Output
from lfx.schema.data import Data

from lfx_bundles.taplio.taplio_common import (
    DOCUMENTATION_URL,
    LINKEDIN_ACTION_NOTICE,
    TaplioAPIError,
    api_key_input,
    envelope_object,
    error_data,
    required_id,
    taplio_request,
    text_value,
    timeout_input,
    with_text,
)


def iso_datetime_with_zone(value: str) -> str:
    """Return the value when it is an ISO 8601 date and time with a time zone, else raise."""
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        parsed = None
    if parsed is None or parsed.tzinfo is None:
        msg = f"Enter the publish time in ISO 8601 with a time zone, such as 2027-01-15T08:00:00Z; got {value!r}."
        raise TaplioAPIError(msg)
    return value


class TaplioSchedulePostComponent(Component):
    """Schedule a post draft; Taplio publishes it on LinkedIn at that time."""

    display_name = "Taplio Schedule Post"
    description = (
        "Schedule a Taplio post draft. Taplio publishes it on LinkedIn at the chosen time, "
        f"until it is unscheduled. Requires the Starter plan or above. {LINKEDIN_ACTION_NOTICE}"
    )
    documentation = DOCUMENTATION_URL
    icon = "Taplio"
    name = "TaplioSchedulePost"

    inputs = [
        api_key_input(),
        MessageTextInput(
            name="draft_id",
            display_name="Draft ID",
            info="The ID of the post draft to schedule.",
            required=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="scheduled_for",
            display_name="Publish At",
            info="When to publish, in ISO 8601 with a time zone, such as 2027-01-15T08:00:00Z.",
            required=True,
            tool_mode=True,
        ),
        timeout_input(),
    ]

    outputs = [
        Output(display_name="Post", name="post", method="schedule_post"),
    ]

    async def schedule_post(self) -> Data:
        """Return the scheduled post, with its ``scheduled_for`` time."""
        try:
            draft_id = required_id(self.draft_id, "draft ID")
            scheduled_for = iso_datetime_with_zone(text_value(self.scheduled_for))
            post = envelope_object(
                await taplio_request(
                    "POST",
                    f"/posts/drafts/{draft_id}/schedule",
                    api_key=self.api_key,
                    timeout=self.timeout,
                    json_body={"scheduled_for": scheduled_for},
                )
            )
        except TaplioAPIError as exc:
            return await error_data(self, exc)

        result = Data(data=with_text(post, str(post.get("content") or "")))
        self.status = result
        return result
