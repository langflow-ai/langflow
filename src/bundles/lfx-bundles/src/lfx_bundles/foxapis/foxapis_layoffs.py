"""FoxAPIs Layoffs component."""

from lfx.custom.custom_component.component import Component
from lfx.io import IntInput, MessageTextInput, Output, SecretStrInput
from lfx.schema.data import Data

from lfx_bundles.foxapis.foxapis_common import call


class FoxAPIsLayoffsComponent(Component):
    display_name = "FoxAPIs Layoffs"
    description = (
        "List US layoff notices with company, place, headcount and the notice link. Each returned "
        "record is charged, so keep the limit small."
    )
    documentation = "https://foxapis.com/docs"
    icon = "Building2"
    name = "FoxAPIsLayoffs"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="FoxAPIs API Key",
            info="Your FoxAPIs key. Free starting credits: https://foxapis.com/trial",
            required=True,
        ),
        MessageTextInput(
            name="company",
            display_name="Company",
            info="Company name words.",
            tool_mode=True,
        ),
        MessageTextInput(
            name="state",
            display_name="State",
            info="Two-letter US state code.",
            tool_mode=True,
        ),
        MessageTextInput(
            name="date_from",
            display_name="Date From",
            info="Notices on or after this date (YYYY-MM-DD).",
            tool_mode=True,
        ),
        MessageTextInput(
            name="date_to",
            display_name="Date To",
            info="Notices on or before this date (YYYY-MM-DD).",
            tool_mode=True,
        ),
        IntInput(
            name="min_employees",
            display_name="Minimum Employees",
            info="Smallest number of affected employees.",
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
            "/v1/layoffs/list",
            query={
                "company": self.company,
                "state": self.state,
                "date_from": self.date_from,
                "date_to": self.date_to,
                "min_employees": self.min_employees or None,
                "limit": self.limit,
            },
        )
        return Data(data=answer if isinstance(answer, dict) else {"result": answer})
