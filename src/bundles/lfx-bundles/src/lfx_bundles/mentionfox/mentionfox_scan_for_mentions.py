"""MentionFox Scan for Mentions component."""

from lfx.custom.custom_component.component import Component
from lfx.io import IntInput, MessageTextInput, Output, SecretStrInput
from lfx.schema.data import Data

from lfx_bundles.mentionfox.mentionfox_common import call_tool


class MentionFoxScanForMentionsComponent(Component):
    display_name = "MentionFox Scan for Mentions"
    description = (
        "What people said about a brand, product or topic in the last day, with a link and a "
        "sentiment for each. This action uses credits from your MentionFox account: "
        "https://mentionfox.com/pricing?ref=langflow"
    )
    documentation = "https://mentionfox.com/?ref=langflow"
    icon = "Search"
    name = "MentionFoxScanForMentions"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="MentionFox API Key",
            info="Your own MentionFox key, from your account: https://mentionfox.com/dashboard/mcp-token?ref=langflow",
            required=True,
        ),
        MessageTextInput(
            name="topic",
            display_name="Topic",
            info="Brand, product, topic or person.",
            required=True,
            tool_mode=True,
        ),
        IntInput(
            name="hours_back",
            display_name="Hours Back",
            info="How far back to look, 1 to 24.",
            value=24,
            tool_mode=True,
        ),
        MessageTextInput(
            name="sources",
            display_name="Sources",
            info="Only these platforms, separated by commas. Leave empty for all.",
            tool_mode=True,
        ),
    ]

    outputs = [Output(display_name="Result", name="result", method="build_result")]

    def build_result(self) -> Data:
        sources = [s.strip() for s in str(self.sources or "").split(",") if s.strip()]
        answer = call_tool(
            self.api_key,
            "scan_for_mentions",
            {"topic": self.topic, "hours_back": self.hours_back, "sources": sources},
        )
        return Data(data=answer)
