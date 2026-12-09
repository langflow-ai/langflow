import httpx
from lfx.custom.custom_component.component import Component
from lfx.inputs.inputs import MessageTextInput, MultilineInput, SecretStrInput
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

SEND_RCS_ENDPOINT = f"{API_BASE_URL}/v2/rcs/messages"


class KudositySendRCSComponent(Component):
    """Send a text RCS message through Kudosity, with an SMS fallback."""

    display_name = "Kudosity Send RCS"
    description = "Send an RCS text message through Kudosity, falling back to SMS on phones without RCS."
    documentation = "https://developers.kudosity.com"
    icon = "Kudosity"
    name = "KudositySendRCSComponent"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Kudosity API Key",
            required=True,
            info="Your Kudosity V2 API key, from the Kudosity app under Settings > API Settings.",
            password=True,
        ),
        MessageTextInput(
            name="rcs_agent_id",
            display_name="RCS Agent ID",
            required=True,
            info="The Agent ID of an approved RCS agent on your Kudosity account. This is not a phone number.",
        ),
        MessageTextInput(
            name="fallback_sender",
            display_name="SMS Fallback Sender",
            required=True,
            info="A virtual number or sender ID on your account. The fallback SMS is sent from it.",
        ),
        MessageTextInput(
            name="recipient",
            display_name="Recipient",
            required=True,
            info="The recipient's mobile number in international (E.164) format.",
            tool_mode=True,
        ),
        MultilineInput(
            name="message",
            display_name="Message",
            required=True,
            info="The RCS message text.",
            tool_mode=True,
        ),
        MultilineInput(
            name="fallback_message",
            display_name="SMS Fallback Message",
            required=False,
            advanced=True,
            info="Text for the fallback SMS. Defaults to the RCS message text.",
        ),
        MessageTextInput(
            name="message_ref",
            display_name="Message Reference",
            required=False,
            advanced=True,
            info="Your own reference for this message. Kudosity echoes it back in webhooks.",
        ),
    ]

    outputs = [
        Output(display_name="Result", name="result", method="kudosity_send_rcs"),
    ]

    def _request_body(self) -> dict:
        """Build the JSON body for ``POST /v2/rcs/messages`` (text content with SMS fallback)."""
        message = self.message or ""
        fallback_message = getattr(self, "fallback_message", None) or message
        body: dict = {
            "sender": clean(self.rcs_agent_id),
            "recipient": clean(self.recipient),
            "content_type": "text",
            "content": {"text": {"message": message}},
            "sms_fallback": {"sender": clean(self.fallback_sender), "message": fallback_message},
        }
        message_ref = clean(getattr(self, "message_ref", None))
        if message_ref:
            body["message_ref"] = message_ref
        return body

    def _send(self) -> dict:
        if not self.api_key:
            raise ValueError(MISSING_KEY_MESSAGE)
        if not clean(self.fallback_sender):
            msg = "SMS Fallback Sender is required: Kudosity sends the fallback SMS from it."
            raise ValueError(msg)
        response = httpx.post(
            SEND_RCS_ENDPOINT,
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

    def kudosity_send_rcs(self) -> Data:
        """Send the RCS message and return the API response (including the message ``id``)."""
        try:
            payload = self._send()
        except httpx.HTTPStatusError as e:
            return self._error_result(http_error_message(e))
        except (httpx.HTTPError, ValueError) as e:
            return self._error_result(str(e))

        if not isinstance(payload, dict):
            return self._error_result("Kudosity returned an unexpected response (expected a JSON object).")

        data = payload.get("data")
        message_id = data.get("id") if isinstance(data, dict) else payload.get("id")
        text = f"RCS message accepted by Kudosity with id {message_id}." if message_id else "RCS message accepted."
        result = Data(text=text, data=payload)
        self.status = result
        return result
