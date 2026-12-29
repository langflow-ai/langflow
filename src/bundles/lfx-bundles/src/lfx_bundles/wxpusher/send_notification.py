"""Send a plain-text notification to one WxPusher recipient."""

from __future__ import annotations

import re

import httpx
from lfx.custom.custom_component.component import Component
from lfx.io import MultilineInput, Output, SecretStrInput
from lfx.schema.data import Data
from pydantic import SecretStr


class WxPusherSendNotificationComponent(Component):
    """Use Simple Push with one credential and a fixed destination."""

    display_name = "WxPusher Send Notification"
    description = "Send a plain-text message to the recipient of a WxPusher Simple Push Token."
    documentation = "https://docs.langflow.org/components-bundle-components"
    icon = "Bell"
    name = "WxPusherSendNotification"

    inputs = [
        SecretStrInput(
            name="spt",
            display_name="Simple Push Token",
            info="The recipient's personal token from WxPusher. Store it as a credential.",
            required=True,
        ),
        MultilineInput(
            name="message_text",
            display_name="Message",
            info="Only this text is sent. Use a short status message and keep sensitive data out of it.",
            required=True,
            tool_mode=True,
        ),
    ]
    outputs = [
        Output(display_name="Result", name="result", method="send_notification"),
    ]

    @staticmethod
    def _accepted(result: object) -> bool:
        if not isinstance(result, dict):
            return False
        accepted_code = 1000
        code = result.get("code")
        return isinstance(code, int) and code == accepted_code and result.get("success", True) is True

    def _error(self, reason: str) -> Data:
        self.status = reason
        return Data(data={"accepted": False, "error": reason, "text": reason})

    async def send_notification(self) -> Data:
        """Return an acceptance result without exposing the message, token, or service response."""
        credential = self.spt
        token = (credential.get_secret_value() if isinstance(credential, SecretStr) else str(credential or "")).strip()
        if not re.fullmatch(r"SPT_[A-Za-z0-9_-]+", token):
            return self._error("Enter one WxPusher Simple Push Token.")
        text = str(self.message_text or "")
        if not text.strip():
            return self._error("Enter a message to send.")

        try:
            async with httpx.AsyncClient(timeout=10.0, follow_redirects=False) as client:
                response = await client.post(
                    "https://wxpusher.zjiecode.com/api/send/message/simple-push",
                    json={"spt": token, "content": text, "contentType": 1},
                )
        except httpx.TimeoutException:
            return self._error("WxPusher timed out. Check the recipient's inbox before retrying.")
        except httpx.RequestError:
            return self._error("Could not confirm the WxPusher request. Check the connection.")

        if response.status_code != httpx.codes.OK:
            return self._error(f"WxPusher returned HTTP {response.status_code}.")
        try:
            result = response.json()
        except (ValueError, RecursionError):
            return self._error("WxPusher returned an invalid JSON response.")
        if not self._accepted(result):
            return self._error("WxPusher did not confirm the request. Check the token and message.")

        # The outer status can indicate success even when a recipient rejects the message.
        recipients = result.get("data")
        if not isinstance(recipients, list) or len(recipients) != 1 or not self._accepted(recipients[0]):
            return self._error("WxPusher did not confirm acceptance for the recipient.")

        self.status = "WxPusher accepted the notification."
        return Data(data={"accepted": True, "text": self.status})
