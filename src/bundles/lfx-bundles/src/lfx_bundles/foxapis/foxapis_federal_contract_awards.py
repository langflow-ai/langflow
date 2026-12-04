"""FoxAPIs Federal Contract Awards component."""

from lfx.custom.custom_component.component import Component
from lfx.io import IntInput, MessageTextInput, Output, SecretStrInput
from lfx.schema.data import Data

from lfx_bundles.foxapis.foxapis_common import call


class FoxAPIsFederalContractAwardsComponent(Component):
    display_name = "FoxAPIs Federal Contract Awards"
    description = (
        "US federal contract awards with recipient, agency, amount, dates and the official record "
        "link. Give exactly one of company, recipient UEI or award id."
    )
    documentation = "https://foxapis.com/docs"
    icon = "Building2"
    name = "FoxAPIsFederalContractAwards"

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
            name="recipient_uei",
            display_name="Recipient UEI",
            info="The 12-character Unique Entity ID of the recipient.",
            tool_mode=True,
        ),
        MessageTextInput(
            name="award_id",
            display_name="Award ID",
            info="One award id.",
            tool_mode=True,
        ),
        IntInput(
            name="page_size",
            display_name="Page Size",
            info="Most records to return.",
            value=10,
            tool_mode=True,
        ),
    ]

    outputs = [Output(display_name="Result", name="result", method="build_result")]

    def build_result(self) -> Data:
        answer = call(
            self.api_key,
            "POST",
            "/v1/contracts/award",
            body={
                "company": self.company,
                "recipient_uei": self.recipient_uei,
                "award_id": self.award_id,
                "page_size": self.page_size,
            },
        )
        return Data(data=answer if isinstance(answer, dict) else {"result": answer})
