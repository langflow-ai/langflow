"""MentionFox Find Buyers Now component."""

from lfx.custom.custom_component.component import Component
from lfx.io import IntInput, MessageTextInput, Output, SecretStrInput
from lfx.schema.data import Data

from lfx_bundles.mentionfox.mentionfox_common import call_tool


class MentionFoxFindBuyersNowComponent(Component):
    display_name = "MentionFox Find Buyers Now"
    description = (
        "Up to 10 companies with a recent filed reason to buy from you. A search that finds none "
        "costs nothing. This action uses credits from your MentionFox account: "
        "https://mentionfox.com/pricing?ref=langflow"
    )
    documentation = "https://mentionfox.com/?ref=langflow"
    icon = "Search"
    name = "MentionFoxFindBuyersNow"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="MentionFox API Key",
            info="Your own MentionFox key, from your account: https://mentionfox.com/dashboard/mcp-token?ref=langflow",
            required=True,
        ),
        MessageTextInput(
            name="url",
            display_name="Website",
            info="The website of the business you sell for.",
            required=True,
            tool_mode=True,
        ),
        IntInput(
            name="days",
            display_name="Days",
            info="Look back 30 or 90 days.",
            value=30,
            tool_mode=True,
        ),
        IntInput(
            name="limit",
            display_name="Limit",
            info="How many companies, up to 10.",
            value=10,
            tool_mode=True,
        ),
        MessageTextInput(
            name="state",
            display_name="State",
            info="Two-letter US state, optional.",
            tool_mode=True,
        ),
    ]

    outputs = [Output(display_name="Result", name="result", method="build_result")]

    def build_result(self) -> Data:
        answer = call_tool(
            self.api_key,
            "find_buyers_now",
            {"url": self.url, "days": self.days, "limit": self.limit, "state": self.state},
        )
        return Data(data=answer)
