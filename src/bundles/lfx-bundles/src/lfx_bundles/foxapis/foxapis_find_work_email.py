"""FoxAPIs Find Work Email component."""

from lfx.custom.custom_component.component import Component
from lfx.io import MessageTextInput, Output, SecretStrInput
from lfx.schema.data import Data

from lfx_bundles.foxapis.foxapis_common import call


class FoxAPIsFindWorkEmailComponent(Component):
    display_name = "FoxAPIs Find Work Email"
    description = (
        "Find the best work email for a person at a company website, with its verification status. "
        "Charged only when an email is found."
    )
    documentation = "https://foxapis.com/docs"
    icon = "Building2"
    name = "FoxAPIsFindWorkEmail"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="FoxAPIs API Key",
            info="Your FoxAPIs key. Free starting credits: https://foxapis.com/trial",
            required=True,
        ),
        MessageTextInput(
            name="website",
            display_name="Website",
            info="Company website or domain, for example example.com.",
            required=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="person_name",
            display_name="Name",
            info="The full name of the person, when known.",
            tool_mode=True,
        ),
    ]

    outputs = [Output(display_name="Result", name="result", method="build_result")]

    def build_result(self) -> Data:
        answer = call(
            self.api_key,
            "POST",
            "/v1/find_email",
            body={
                "website": self.website,
                "name": self.person_name,
            },
        )
        return Data(data=answer if isinstance(answer, dict) else {"result": answer})
