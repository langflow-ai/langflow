"""MentionFox Draft Follow-up component."""

from lfx.custom.custom_component.component import Component
from lfx.io import MessageTextInput, Output, SecretStrInput
from lfx.schema.data import Data

from lfx_bundles.mentionfox.mentionfox_common import call_tool


class MentionFoxDraftFollowUpComponent(Component):
    display_name = "MentionFox Draft Follow-up"
    description = (
        "Three follow-up drafts with different angles, from your own history with one of your "
        "leads. Nothing is sent. This action uses credits from your MentionFox account: "
        "https://mentionfox.com/pricing?ref=langflow"
    )
    documentation = "https://mentionfox.com/?ref=langflow"
    icon = "Search"
    name = "MentionFoxDraftFollowUp"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="MentionFox API Key",
            info="Your own MentionFox key, from your account: https://mentionfox.com/dashboard/mcp-token?ref=langflow",
            required=True,
        ),
        MessageTextInput(
            name="lead",
            display_name="Lead",
            info="An email address, profile address or CRM contact ID of one of your leads.",
            required=True,
            tool_mode=True,
        ),
    ]

    outputs = [Output(display_name="Result", name="result", method="build_result")]

    def build_result(self) -> Data:
        answer = call_tool(
            self.api_key,
            "draft_follow_up",
            {"lead": self.lead},
        )
        return Data(data=answer)
