import json
from typing import Any

from lfx.base.triggers.base import TRIGGER_EVENT_FIELD
from lfx.custom.custom_component.component import Component
from lfx.io import BoolInput, MultilineInput, Output
from lfx.schema.data import Data


class WebhookComponent(Component):
    display_name = "Webhook"
    description = "Receive a JSON request using a Langflow API key or a signed webhook URL."
    documentation: str = "https://docs.langflow.org/component-webhook"
    name = "Webhook"
    icon = "webhook"

    inputs = [
        BoolInput(
            name="signed_requests",
            display_name="Signed requests",
            info="Save to set up a separate URL and signing secret. Turning this off pauses the signed trigger.",
            value=False,
            real_time_refresh=True,
            input_types=[],
        ),
        MultilineInput(
            name="data",
            display_name="Payload",
            info="Receives a payload from external systems via HTTP POST.",
            advanced=True,
        ),
        MultilineInput(
            name="curl",
            display_name="cURL",
            value="CURL_WEBHOOK",
            advanced=True,
            input_types=[],
        ),
        MultilineInput(
            name="endpoint",
            display_name="Endpoint",
            value="BACKEND_URL",
            advanced=False,
            copy_field=True,
            input_types=[],
        ),
        MultilineInput(name=TRIGGER_EVENT_FIELD, show=False, input_types=[]),
        MultilineInput(
            name="payload_schema",
            display_name="Payload schema",
            info="Optional JSON object describing the expected request body.",
            value="",
            input_types=[],
            advanced=True,
            show=False,
        ),
        BoolInput(
            name="share_session",
            display_name="Share session across deliveries",
            info="Use the same session for all deliveries so downstream agents retain memory between calls.",
            value=False,
            advanced=True,
            show=False,
        ),
    ]
    outputs = [
        Output(display_name="JSON", name="output_data", method="build_data"),
    ]

    def update_build_config(self, build_config: dict, field_value: Any, field_name: str | None = None) -> dict:
        if field_name == "signed_requests":
            for name in ("endpoint", "curl", "data"):
                build_config[name]["show"] = not field_value
            for name in ("payload_schema", "share_session"):
                build_config[name]["show"] = bool(field_value)
        return build_config

    async def update_frontend_node(self, new_frontend_node: dict, current_frontend_node: dict):
        """Restore the matching fields when updating a saved component."""
        node = await super().update_frontend_node(new_frontend_node, current_frontend_node)
        template = node["template"]
        self.update_build_config(template, template["signed_requests"]["value"], "signed_requests")
        return node

    def build_data(self) -> Data:
        if self.signed_requests:
            # Keep the event metadata in the inspector. The JSON output always carries the request body.
            try:
                event = json.loads(self.event_payload or "{}")
            except json.JSONDecodeError:
                event = {}
            payload = event.get("payload") if isinstance(event, dict) else None
            delivery = payload.get("delivery") if isinstance(payload, dict) else None
            if not isinstance(delivery, dict):
                self.status = "No signed webhook delivery."
                return Data(data={})
            data = Data(data=delivery)
            self.status = data
            return data
        message: str | Data = ""
        if not self.data:
            self.status = "No data provided."
            return Data(data={})
        try:
            my_data = self.data.replace('"\n"', '"\\n"')
            body = json.loads(my_data or "{}")
        except json.JSONDecodeError:
            body = {"payload": self.data}
            message = f"Invalid JSON payload. Please check the format.\n\n{self.data}"
        data = Data(data=body)
        if not message:
            message = data
        self.status = message
        return data
