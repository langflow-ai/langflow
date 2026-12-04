"""MentionFox Find Contact Details component."""

from lfx.custom.custom_component.component import Component
from lfx.io import MessageTextInput, Output, SecretStrInput
from lfx.schema.data import Data

from lfx_bundles.mentionfox.mentionfox_common import call_tool


class MentionFoxEnrichPersonComponent(Component):
    display_name = "MentionFox Find Contact Details"
    description = (
        "How to reach one person: email, phone where there is one, profile links and current role. "
        "This action uses credits from your MentionFox account: "
        "https://mentionfox.com/pricing?ref=langflow"
    )
    documentation = "https://mentionfox.com/?ref=langflow"
    icon = "Search"
    name = "MentionFoxEnrichPerson"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="MentionFox API Key",
            info="Your own MentionFox key, from your account: https://mentionfox.com/dashboard/mcp-token?ref=langflow",
            required=True,
        ),
        MessageTextInput(
            name="person_name",
            display_name="Name",
            info="Their name.",
            required=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="company",
            display_name="Company",
            info="Their employer. Helps with common names.",
            tool_mode=True,
        ),
    ]

    outputs = [Output(display_name="Result", name="result", method="build_result")]

    def build_result(self) -> Data:
        answer = call_tool(
            self.api_key,
            "enrich_person",
            {"name": self.person_name, "company": self.company},
        )
        return Data(data=answer)
