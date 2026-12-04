"""FoxAPIs Enrich Person component."""

from lfx.custom.custom_component.component import Component
from lfx.io import MessageTextInput, Output, SecretStrInput
from lfx.schema.data import Data

from lfx_bundles.foxapis.foxapis_common import call


class FoxAPIsEnrichPersonComponent(Component):
    display_name = "FoxAPIs Enrich Person"
    description = "Resolve a named person to sourced identity and contact fields."
    documentation = "https://foxapis.com/docs"
    icon = "Building2"
    name = "FoxAPIsEnrichPerson"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="FoxAPIs API Key",
            info="Your FoxAPIs key. Free starting credits: https://foxapis.com/trial",
            required=True,
        ),
        MessageTextInput(
            name="person_name",
            display_name="Name",
            info="Full name of the person.",
            required=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="company",
            display_name="Company",
            info="Their company, if known.",
            tool_mode=True,
        ),
        MessageTextInput(
            name="title",
            display_name="Title",
            info="Their job title, if known.",
            tool_mode=True,
        ),
        MessageTextInput(
            name="linkedin_url",
            display_name="LinkedIn URL",
            info="LinkedIn profile address, if known.",
            tool_mode=True,
        ),
        MessageTextInput(
            name="domain",
            display_name="Domain",
            info="Company web domain, if known.",
            tool_mode=True,
        ),
    ]

    outputs = [Output(display_name="Result", name="result", method="build_result")]

    def build_result(self) -> Data:
        answer = call(
            self.api_key,
            "POST",
            "/v1/enrich_person",
            body={
                "name": self.person_name,
                "company": self.company,
                "title": self.title,
                "linkedin_url": self.linkedin_url,
                "domain": self.domain,
                "mode": "light",
            },
        )
        return Data(data=answer if isinstance(answer, dict) else {"result": answer})
