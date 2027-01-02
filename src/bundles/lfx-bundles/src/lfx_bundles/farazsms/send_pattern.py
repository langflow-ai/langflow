"""Send pattern-based SMS and verification codes with Faraz SMS."""

import json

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


class FarazSmsSendPatternComponent(Component):
    display_name = "Faraz SMS Send Pattern"
    description = "Send an approved Faraz SMS template, such as a one-time verification code."
    documentation = DOCUMENTATION_URL
    icon = "FarazSMS"
    name = "FarazSmsSendPatternComponent"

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
            name="recipient",
            display_name="Recipient",
            info="The recipient's Iranian mobile number, such as 09120000000.",
            required=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="pattern_code",
            display_name="Pattern Code",
            info="The code of an approved pattern in the Faraz SMS panel.",
            required=True,
        ),
        MultilineInput(
            name="attributes",
            display_name="Pattern Attributes",
            info='A JSON object mapping pattern variable names to values, such as {"code": "123456"}.',
            value="{}",
            required=False,
            tool_mode=True,
        ),
    ]

    outputs = [Output(display_name="Output", name="output", method="build_output")]

    async def build_output(self) -> Data:
        try:
            line, fmt = send_settings(self.line_number, self.number_format)
            recipient = normalize_phone(self.recipient)
            code = str(self.pattern_code or "").strip()
            if not code:
                msg = "Faraz SMS pattern code is required."
                raise FarazSmsError(msg)
            try:
                attributes = json.loads(str(self.attributes or "").strip() or "{}")
            except json.JSONDecodeError as exc:
                msg = "Faraz SMS pattern attributes must be a valid JSON object."
                raise FarazSmsError(msg) from exc
            if not isinstance(attributes, dict):
                msg = "Faraz SMS pattern attributes must be a JSON object."
                raise FarazSmsError(msg)
            if any(not isinstance(v, (str, int, float)) or isinstance(v, bool) for v in attributes.values()):
                msg = "Faraz SMS pattern attribute values must be strings or numbers."
                raise FarazSmsError(msg)
            result = await farazsms_request(
                "POST",
                "/ws/v1/sms/pattern",
                self.api_key,
                {
                    "code": code,
                    "attributes": {k: str(v) for k, v in attributes.items()},
                    "recipient": recipient,
                    "line_number": line,
                    "number_format": fmt,
                },
            )
        except FarazSmsError as exc:
            result = {"error": str(exc)}
        self.status = result
        return Data(value=result)
