"""Read Faraz SMS account balance and accessible sender lines."""

from lfx.custom.custom_component.component import Component
from lfx.io import DropdownInput, Output, SecretStrInput
from lfx.schema.data import Data

from lfx_bundles.farazsms.farazsms_common import (
    API_KEY_INFO,
    DOCUMENTATION_URL,
    FarazSmsError,
    farazsms_request,
)


class FarazSmsAccountComponent(Component):
    display_name = "Faraz SMS Account"
    description = "Get the Faraz SMS account balance or list accessible sender lines."
    documentation = DOCUMENTATION_URL
    icon = "FarazSMS"
    name = "FarazSmsAccountComponent"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Faraz SMS API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        DropdownInput(
            name="operation",
            display_name="Operation",
            options=["Balance", "Sender Lines"],
            value="Balance",
        ),
    ]

    outputs = [Output(display_name="Output", name="output", method="build_output")]

    async def build_output(self) -> Data:
        try:
            paths = {"Balance": "/ws/v1/account/balance", "Sender Lines": "/ws/v1/lines/accessible"}
            if self.operation not in paths:
                msg = "Unknown Faraz SMS account operation."
                raise FarazSmsError(msg)
            result = await farazsms_request("GET", paths[self.operation], self.api_key)
        except FarazSmsError as exc:
            result = {"error": str(exc)}
        self.status = result
        return Data(value=result)
