"""FoxAPIs Company Snapshot component."""

from lfx.custom.custom_component.component import Component
from lfx.io import DropdownInput, MessageTextInput, Output, SecretStrInput
from lfx.schema.data import Data

from lfx_bundles.foxapis.foxapis_common import call


class FoxAPIsCompanySnapshotComponent(Component):
    display_name = "FoxAPIs Company Snapshot"
    description = (
        "Short sourced snapshot of one company, written for one decision. It runs in the background "
        "and this component waits for the result."
    )
    documentation = "https://foxapis.com/docs"
    icon = "Building2"
    name = "FoxAPIsCompanySnapshot"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="FoxAPIs API Key",
            info="Your FoxAPIs key. Free starting credits: https://foxapis.com/trial",
            required=True,
        ),
        DropdownInput(
            name="angle",
            display_name="Angle",
            info="The decision the snapshot is for.",
            options=[
                "supplier_contract",
                "job_offer",
                "acquirer",
                "acquihire",
                "lender_landlord",
                "selling_to",
                "investor_partner",
                "reseller",
                "compete",
                "franchise",
            ],
            required=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="company_name",
            display_name="Company Name",
            info="Company name.",
            tool_mode=True,
        ),
        MessageTextInput(
            name="domain",
            display_name="Domain",
            info="Company web domain.",
            tool_mode=True,
        ),
    ]

    outputs = [Output(display_name="Result", name="result", method="build_result")]

    def build_result(self) -> Data:
        answer = call(
            self.api_key,
            "POST",
            "/v1/get_company_snapshot",
            body={
                "angle": self.angle,
                "name": self.company_name,
                "domain": self.domain,
            },
        )
        return Data(data=answer if isinstance(answer, dict) else {"result": answer})
