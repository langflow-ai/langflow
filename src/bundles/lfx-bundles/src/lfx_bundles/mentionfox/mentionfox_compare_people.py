"""MentionFox Compare People component."""

from lfx.custom.custom_component.component import Component
from lfx.io import MessageTextInput, MultilineInput, Output, SecretStrInput
from lfx.schema.data import Data

from lfx_bundles.mentionfox.mentionfox_common import MentionFoxError, call_tool


class MentionFoxComparePeopleComponent(Component):
    display_name = "MentionFox Compare People"
    description = (
        "Two to five people side by side. This action uses credits from your MentionFox account: "
        "https://mentionfox.com/pricing?ref=langflow"
    )
    documentation = "https://mentionfox.com/?ref=langflow"
    icon = "Search"
    name = "MentionFoxComparePeople"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="MentionFox API Key",
            info="Your own MentionFox key, from your account: https://mentionfox.com/dashboard/mcp-token?ref=langflow",
            required=True,
        ),
        MultilineInput(
            name="people",
            display_name="People",
            info="Two to five names, one per line.",
            required=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="context",
            display_name="Context",
            info="What the comparison is for.",
            tool_mode=True,
        ),
    ]

    outputs = [Output(display_name="Result", name="result", method="build_result")]

    def build_result(self) -> Data:
        people = [p.strip() for p in str(self.people or "").splitlines() if p.strip()]
        if not 2 <= len(people) <= 5:  # noqa: PLR2004
            msg = "Give two to five names, one per line."
            raise MentionFoxError(msg)
        answer = call_tool(
            self.api_key,
            "compare_people",
            {"people": people, "context": self.context},
        )
        return Data(data=answer)
