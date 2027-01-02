"""Send simple SMS messages with Faraz SMS."""

import re

from lfx.custom.custom_component.component import Component
from lfx.io import DropdownInput, MessageTextInput, MultilineInput, Output, SecretStrInput
from lfx.schema.data import Data

from lfx_bundles.farazsms.farazsms_common import (
    API_KEY_INFO,
    DOCUMENTATION_URL,
    FarazSmsError,
    farazsms_request,
    normalize_phone,
    send_settings,
)


class FarazSmsSendSMSComponent(Component):
    display_name = "Faraz SMS Send SMS"
    description = "Send an SMS message to Iranian mobile numbers through Faraz SMS."
    documentation = DOCUMENTATION_URL
    icon = "FarazSMS"
    name = "FarazSmsSendSMSComponent"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Faraz SMS API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        MessageTextInput(
            name="line_number",
            display_name="Sender Line",
            info="Faraz SMS sender line. The default shared service line is 3000505.",
            value="3000505",
            required=True,
        ),
        DropdownInput(
            name="number_format",
            display_name="Number Format",
            info="Render digits in the SMS as English or Persian numerals.",
            options=["english", "persian"],
            value="english",
            advanced=True,
        ),
        MessageTextInput(
            name="recipients",
            display_name="Recipients",
            info="Iranian mobile numbers separated by commas or new lines, such as 09120000000 or +989120000000.",
            required=True,
            tool_mode=True,
        ),
        MultilineInput(
            name="text",
            display_name="Message",
            info="The message body to send.",
            required=True,
            tool_mode=True,
        ),
    ]

    outputs = [Output(display_name="Output", name="output", method="build_output")]

    async def build_output(self) -> Data:
        try:
            line, fmt = send_settings(self.line_number, self.number_format)
            recipients = [
                normalize_phone(item) for item in re.split(r"[,;\n]+", str(self.recipients or "")) if item.strip()
            ]
            if not recipients:
                msg = "At least one Faraz SMS recipient is required."
                raise FarazSmsError(msg)
            text = str(self.text or "")
            if not text.strip():
                msg = "Faraz SMS message content cannot be empty."
                raise FarazSmsError(msg)
            result = await farazsms_request(
                "POST",
                "/ws/v1/sms/simple",
                self.api_key,
                {
                    "line_number": line,
                    "text": text,
                    "recipients": list(dict.fromkeys(recipients)),
                    "number_format": fmt,
                },
            )
        except FarazSmsError as exc:
            result = {"error": str(exc)}
        self.status = result
        return Data(value=result)
