"""FoxAPIs Executive Changes component."""

from lfx.custom.custom_component.component import Component
from lfx.io import IntInput, MessageTextInput, Output, SecretStrInput
from lfx.schema.data import Data

from lfx_bundles.foxapis.foxapis_common import call


class FoxAPIsExecutiveChangesComponent(Component):
    display_name = "FoxAPIs Executive Changes"
    description = (
        "Executive appointments and departures reported in company filings, newest first, with the "
        "filing link. Each returned filing is charged, so keep the page size small."
    )
    documentation = "https://foxapis.com/docs"
    icon = "Building2"
    name = "FoxAPIsExecutiveChanges"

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
            info="Words from the company name.",
            tool_mode=True,
        ),
        MessageTextInput(
            name="person",
            display_name="Person",
            info="First and last name of the person.",
            tool_mode=True,
        ),
        IntInput(
            name="cik",
            display_name="CIK",
            info="The company registry number (CIK).",
            tool_mode=True,
        ),
        MessageTextInput(
            name="filed_from",
            display_name="Filed From",
            info="Filed on or after this date (YYYY-MM-DD).",
            tool_mode=True,
        ),
        MessageTextInput(
            name="filed_to",
            display_name="Filed To",
            info="Filed on or before this date (YYYY-MM-DD).",
            tool_mode=True,
        ),
        IntInput(
            name="page_size",
            display_name="Page Size",
            info="Most filings to return.",
            value=10,
            tool_mode=True,
        ),
    ]

    outputs = [Output(display_name="Result", name="result", method="build_result")]

    def build_result(self) -> Data:
        answer = call(
            self.api_key,
            "POST",
            "/v1/executive_changes",
            body={
                "company": self.company,
                "person": self.person,
                "cik": self.cik or None,
                "filed_from": self.filed_from,
                "filed_to": self.filed_to,
                "page_size": self.page_size,
            },
        )
        return Data(data=answer if isinstance(answer, dict) else {"result": answer})
