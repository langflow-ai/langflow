"""Write a suggested reply to one review with Grades.com. Nothing is posted."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import FloatInput, MessageTextInput, MultilineInput, Output, SecretStrInput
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
    uuid_param,
)

MAX_INSTRUCTIONS_LENGTH = 1000


class GradesReplyDraftComponent(Component):
    """Return a suggested reply to one review. It only returns text: nothing is saved or posted."""

    display_name = "Grades.com Reply Draft"
    description = (
        "Write a suggested reply to one customer review, in the voice the business set in Grades.com. "
        "It only returns text: nothing is saved or posted anywhere. Show the draft to a person. "
        "Each call uses one AI draft of the plan's monthly limit."
    )
    documentation = DOCUMENTATION_URL
    icon = "Star"
    name = "GradesReplyDraft"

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
            name="review_id",
            display_name="Review ID",
            info="The ID of the review, from the Grades.com Reviews Search component.",
            required=True,
            tool_mode=True,
        ),
        MultilineInput(
            name="instructions",
            display_name="Instructions",
            info=f"Optional wishes for the reply, such as what to mention or avoid. "
            f"At most {MAX_INSTRUCTIONS_LENGTH:,} characters.",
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
        Output(display_name="Draft", name="draft", method="draft_reply"),
    ]

    async def draft_reply(self) -> Data:
        """Return the draft as ``text``."""
        try:
            business = uuid_param(self.business_id, "Business ID")
            review = uuid_param(self.review_id, "Review ID")
            wishes = str(self.instructions or "").strip()
            if len(wishes) > MAX_INSTRUCTIONS_LENGTH:
                msg = f"Instructions can have at most {MAX_INSTRUCTIONS_LENGTH:,} characters."
                raise GradesAPIError(msg)
            result = await grades_call(
                "POST",
                f"/companies/{business}/reviews/{review}/reply-draft",
                api_key=self.api_key,
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
                body={"instructions": wishes} if wishes else {},
            )
            data = as_object(result.get("data"))
            if not data.get("draft"):
                msg = "The draft is not ready yet. Please try again in a minute."
                raise GradesAPIError(msg)
        except GradesAPIError as exc:
            await logger.aerror(str(exc))
            self.status = str(exc)
            return Data(data={"error": str(exc), "text": str(exc)})

        draft = Data(
            data={
                "review_id": review,
                "draft": str(data["draft"]),
                "needs_review": bool(data.get("needs_review")),
                "remaining_this_month": data.get("remaining_this_month"),
                "text": str(data["draft"]),
            },
        )
        self.status = draft
        return draft
