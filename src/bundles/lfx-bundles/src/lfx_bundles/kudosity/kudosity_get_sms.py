from urllib.parse import quote

import httpx
from lfx.custom.custom_component.component import Component
from lfx.inputs.inputs import MessageTextInput, SecretStrInput
from lfx.schema.data import Data
from lfx.template.field.base import Output

from lfx_bundles.kudosity.kudosity_common import (
    API_BASE_URL,
    MISSING_KEY_MESSAGE,
    TIMEOUT_SECONDS,
    clean,
    http_error_message,
    kudosity_headers,
)

GET_SMS_ENDPOINT = f"{API_BASE_URL}/v2/sms/{{message_id}}"


class KudosityGetSMSComponent(Component):
    """Look up an SMS sent through Kudosity, including its delivery status."""

    display_name = "Kudosity Get SMS"
    description = "Get an SMS sent through Kudosity, including its delivery status."
    documentation = "https://developers.kudosity.com"
    icon = "Kudosity"
    name = "KudosityGetSMSComponent"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Kudosity API Key",
            required=True,
            info="Your Kudosity V2 API key, from the Kudosity app under Settings > API Settings.",
            password=True,
        ),
        MessageTextInput(
            name="message_id",
            display_name="Message ID",
            required=True,
            info="The id returned when the SMS was sent.",
            tool_mode=True,
        ),
    ]

    outputs = [
        Output(display_name="Message", name="message", method="kudosity_get_sms"),
    ]

    def _fetch(self) -> dict:
        if not self.api_key:
            raise ValueError(MISSING_KEY_MESSAGE)
        message_id = clean(self.message_id)
        if not message_id:
            msg = "Message ID is required."
            raise ValueError(msg)
        response = httpx.get(
            GET_SMS_ENDPOINT.format(message_id=quote(message_id, safe="")),
            headers=kudosity_headers(self.api_key),
            timeout=TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        return response.json()

    def _error_result(self, message: str) -> Data:
        result = Data(text=message, data={"error": message})
        self.status = result
        return result

    def kudosity_get_sms(self) -> Data:
        """Return the message record as reported by Kudosity."""
        try:
            payload = self._fetch()
        except httpx.HTTPStatusError as e:
            return self._error_result(http_error_message(e))
        except (httpx.HTTPError, ValueError) as e:
            return self._error_result(str(e))

        if not isinstance(payload, dict):
            return self._error_result("Kudosity returned an unexpected response (expected a JSON object).")

        status = payload.get("status")
        text = f"Message {payload.get('id', clean(self.message_id))}: {status}" if status else str(payload)
        result = Data(text=text, data=payload)
        self.status = result
        return result
