"""MentionFox Source Check component."""

from lfx.custom.custom_component.component import Component
from lfx.io import MessageTextInput, Output, SecretStrInput
from lfx.schema.data import Data

from lfx_bundles.mentionfox.mentionfox_common import call_tool


class MentionFoxSourceCheckComponent(Component):
    display_name = "MentionFox Source Check"
    description = (
        "Check that someone is who they say they are. Paste a pitch, a name or a link; the claims "
        "are checked against the official lists that record them. Answers verified, partly "
        "verified, could not verify or contradicted. This action uses credits from your MentionFox "
        "account: https://mentionfox.com/pricing?ref=langflow"
    )
    documentation = "https://mentionfox.com/?ref=langflow"
    icon = "Search"
    name = "MentionFoxSourceCheck"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="MentionFox API Key",
            info="Your own MentionFox key, from your account: https://mentionfox.com/dashboard/mcp-token?ref=langflow",
            required=True,
        ),
        MessageTextInput(
            name="input_text",
            display_name="Pitch, Name or Link",
            info="The pitch, name or link to check.",
            required=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="person_name",
            display_name="Name",
            info="Their name, if known.",
            tool_mode=True,
        ),
        MessageTextInput(
            name="claimed_title",
            display_name="Claimed Title",
            info="The title they claim, if known.",
            tool_mode=True,
        ),
        MessageTextInput(
            name="employer",
            display_name="Employer",
            info="The employer they claim, if known.",
            tool_mode=True,
        ),
    ]

    outputs = [Output(display_name="Result", name="result", method="build_result")]

    def build_result(self) -> Data:
        answer = call_tool(
            self.api_key,
            "source_check",
            {
                "input": self.input_text,
                "name": self.person_name,
                "title": self.claimed_title,
                "employer": self.employer,
            },
        )
        return Data(data=answer)
