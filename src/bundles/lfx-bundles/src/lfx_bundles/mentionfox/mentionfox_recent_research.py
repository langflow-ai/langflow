"""MentionFox Recent Research component."""

from lfx.custom.custom_component.component import Component
from lfx.io import IntInput, Output, SecretStrInput
from lfx.schema.data import Data

from lfx_bundles.mentionfox.mentionfox_common import call_tool


class MentionFoxRecentResearchComponent(Component):
    display_name = "MentionFox Recent Research"
    description = "Your own MentionFox history: people researched, write-ups made, calls run. Free: it uses no credits."
    documentation = "https://mentionfox.com/?ref=langflow"
    icon = "Search"
    name = "MentionFoxRecentResearch"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="MentionFox API Key",
            info="Your own MentionFox key, from your account: https://mentionfox.com/dashboard/mcp-token?ref=langflow",
            required=True,
        ),
        IntInput(
            name="limit",
            display_name="Limit",
            info="How many entries.",
            value=10,
            tool_mode=True,
        ),
    ]

    outputs = [Output(display_name="Result", name="result", method="build_result")]

    def build_result(self) -> Data:
        answer = call_tool(
            self.api_key,
            "get_my_recent_research",
            {"limit": self.limit},
        )
        return Data(data=answer)
