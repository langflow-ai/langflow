"""MentionFox Order Full Report component."""

from lfx.custom.custom_component.component import Component
from lfx.io import MessageTextInput, Output, SecretStrInput
from lfx.schema.data import Data

from lfx_bundles.mentionfox.mentionfox_common import call_tool


class MentionFoxOrderFullReportComponent(Component):
    display_name = "MentionFox Order Full Report"
    description = (
        "Order the long written report on one subject, ending with its sources. Needs a MentionFox "
        "plan that includes it. This action uses credits from your MentionFox account: "
        "https://mentionfox.com/pricing?ref=langflow"
    )
    documentation = "https://mentionfox.com/?ref=langflow"
    icon = "Search"
    name = "MentionFoxOrderFullReport"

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
            info="Who or what to report on.",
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
            info="Employer, if the subject is a person.",
            tool_mode=True,
        ),
    ]

    outputs = [Output(display_name="Result", name="result", method="build_result")]

    def build_result(self) -> Data:
        answer = call_tool(
            self.api_key,
            "get_full_report",
            {"subject": self.subject, "subject_type": self.subject_type, "company": self.company},
        )
        return Data(data=answer)
