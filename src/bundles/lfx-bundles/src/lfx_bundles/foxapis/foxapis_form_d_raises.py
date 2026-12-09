"""FoxAPIs Form D Raises component."""

from lfx.custom.custom_component.component import Component
from lfx.io import IntInput, MessageTextInput, Output, SecretStrInput
from lfx.schema.data import Data

from lfx_bundles.foxapis.foxapis_common import call


class FoxAPIsFormDRaisesComponent(Component):
    display_name = "FoxAPIs Form D Raises"
    description = (
        "List recent private-placement raises filed on Form D, newest first, each with its record "
        "link. Each returned record is charged, so keep the limit small."
    )
    documentation = "https://foxapis.com/docs"
    icon = "Building2"
    name = "FoxAPIsFormDRaises"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="FoxAPIs API Key",
            info="Your FoxAPIs key. Free starting credits: https://foxapis.com/trial",
            required=True,
        ),
        MessageTextInput(
            name="state",
            display_name="State",
            info="Two-letter US state code.",
            tool_mode=True,
        ),
        MessageTextInput(
            name="industry",
            display_name="Industry",
            info="Industry group text.",
            tool_mode=True,
        ),
        IntInput(
            name="amount_min",
            display_name="Minimum Amount (USD)",
            info="Smallest amount sold, in US dollars.",
            tool_mode=True,
        ),
        MessageTextInput(
            name="date_from",
            display_name="Date From",
            info="Filed on or after this date (YYYY-MM-DD).",
            tool_mode=True,
        ),
        MessageTextInput(
            name="date_to",
            display_name="Date To",
            info="Filed on or before this date (YYYY-MM-DD).",
            tool_mode=True,
        ),
        IntInput(
            name="limit",
            display_name="Limit",
            info="Most records to return.",
            value=10,
            tool_mode=True,
        ),
    ]

    outputs = [Output(display_name="Result", name="result", method="build_result")]

    def build_result(self) -> Data:
        answer = call(
            self.api_key,
            "GET",
            "/v1/raises/form-d/list",
            query={
                "state": self.state,
                "industry": self.industry,
                "amount_min": self.amount_min or None,
                "date_from": self.date_from,
                "date_to": self.date_to,
                "limit": self.limit,
            },
        )
        return Data(data=answer if isinstance(answer, dict) else {"result": answer})
