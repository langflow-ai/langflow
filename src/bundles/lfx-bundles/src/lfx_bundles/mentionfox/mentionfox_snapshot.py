"""MentionFox Snapshot component."""

from lfx.custom.custom_component.component import Component
from lfx.io import MessageTextInput, Output, SecretStrInput
from lfx.schema.data import Data

from lfx_bundles.mentionfox.mentionfox_common import call_tool


class MentionFoxSnapshotComponent(Component):
    display_name = "MentionFox Snapshot"
    description = (
        "A short brief on a company, person or publication: red flags with sources, who runs it, "
        "who funded it. This action uses credits from your MentionFox account: "
        "https://mentionfox.com/pricing?ref=langflow"
    )
    documentation = "https://mentionfox.com/?ref=langflow"
    icon = "Search"
    name = "MentionFoxSnapshot"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="MentionFox API Key",
            info="Your own MentionFox key, from your account: https://mentionfox.com/dashboard/mcp-token?ref=langflow",
            required=True,
        ),
        MessageTextInput(
            name="subject",
            display_name="Subject",
            info="Who or what to look up.",
            required=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="subject_type",
            display_name="Subject Type",
            info="Kind of subject, for example company, founder, investor, executive or publication.",
            required=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="company",
            display_name="Company",
            info="Employer, when the subject is a person with a common name.",
            tool_mode=True,
        ),
    ]

    outputs = [Output(display_name="Result", name="result", method="build_result")]

    def build_result(self) -> Data:
        answer = call_tool(
            self.api_key,
            "get_snapshot",
            {"subject": self.subject, "subject_type": self.subject_type, "company": self.company},
        )
        return Data(data=answer)
