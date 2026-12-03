import httpx
from lfx.custom.custom_component.component import Component
from lfx.inputs.inputs import BoolInput, MessageTextInput, MultilineInput, SecretStrInput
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

SEND_SMS_ENDPOINT = f"{API_BASE_URL}/v2/sms"


class KudositySendSMSComponent(Component):
    """Send an SMS through the Kudosity V2 messaging API."""

    display_name = "Kudosity Send SMS"
    description = "Send an SMS message through the Kudosity messaging API."
    documentation = "https://developers.kudosity.com"
    icon = "Kudosity"
    name = "KudositySendSMSComponent"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Kudosity API Key",
            required=True,
            info="Your Kudosity V2 API key, from the Kudosity app under Settings > API Settings.",
            password=True,
        ),
        MessageTextInput(
            name="sender",
            display_name="Sender",
            required=True,
            info="A virtual number or sender ID assigned to your Kudosity account for the destination country.",
        ),
        MessageTextInput(
            name="recipient",
            display_name="Recipient",
            required=True,
            info="The recipient's mobile number in international format, for example 61400000000.",
            tool_mode=True,
        ),
        MultilineInput(
            name="message",
            display_name="Message",
            required=True,
            info="The message body. Include [opt-out-link] to have Kudosity insert a per-recipient opt-out link.",
            tool_mode=True,
        ),
        MessageTextInput(
            name="message_ref",
            display_name="Message Reference",
            required=False,
            advanced=True,
            info="Your own reference for this message. Kudosity echoes it back in delivery and reply webhooks.",
        ),
        BoolInput(
            name="track_links",
            display_name="Track Links",
            value=False,
            required=False,
            advanced=True,
            info="Shorten and track links in the message body.",
        ),
    ]

    outputs = [
        # The method name is also the tool name in tool mode; keep it provider-specific
        # so an Agent can hold this tool next to other SMS tools.
        Output(display_name="Result", name="result", method="kudosity_send_sms"),
    ]

    def _request_body(self) -> dict:
        """Build the JSON body for ``POST /v2/sms``."""
        body: dict = {
            "recipient": clean(self.recipient),
            "sender": clean(self.sender),
            "message": self.message or "",
        }
        message_ref = clean(getattr(self, "message_ref", None))
        if message_ref:
            body["message_ref"] = message_ref
        if getattr(self, "track_links", False):
            body["track_links"] = True
        return body

    def _send(self) -> dict:
        if not self.api_key:
            raise ValueError(MISSING_KEY_MESSAGE)
        response = httpx.post(
            SEND_SMS_ENDPOINT,
            json=self._request_body(),
            headers=kudosity_headers(self.api_key),
            timeout=TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        return response.json()

    def _error_result(self, message: str) -> Data:
        result = Data(text=message, data={"error": message})
        self.status = result
        return result

    def kudosity_send_sms(self) -> Data:
        """Send the SMS and return the API response (including the message ``id``)."""
        try:
            payload = self._send()
        except httpx.HTTPStatusError as e:
            return self._error_result(http_error_message(e))
        except (httpx.HTTPError, ValueError) as e:
            return self._error_result(str(e))

        if not isinstance(payload, dict):
            return self._error_result("Kudosity returned an unexpected response (expected a JSON object).")

        message_id = payload.get("id")
        text = f"SMS accepted by Kudosity with id {message_id}." if message_id else "SMS accepted by Kudosity."
        result = Data(text=text, data=payload)
        self.status = result
        return result
