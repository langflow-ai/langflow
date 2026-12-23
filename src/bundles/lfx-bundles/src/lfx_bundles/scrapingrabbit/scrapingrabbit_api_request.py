"""Call any ScrapingRabbit endpoint."""

from __future__ import annotations

import json
import re

from lfx.custom.custom_component.component import Component
from lfx.io import FloatInput, MessageTextInput, Output, SecretStrInput
from lfx.schema.data import Data

from lfx_bundles.scrapingrabbit.scrapingrabbit_common import (
    API_KEY_INFO,
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    ScrapingRabbitAPIError,
    error_data,
    scrapingrabbit_request,
)

_PATH = re.compile(r"(/[a-z0-9]+(-[a-z0-9]+)*)+")


class ScrapingRabbitAPIRequestComponent(Component):
    """Send a GET request to any ScrapingRabbit endpoint.

    The default path reads the account's credit balance. That request is free, so it is
    also a way to check an API key.
    """

    display_name = "ScrapingRabbit API Request"
    description = "Call any ScrapingRabbit GET endpoint by its path. The default path returns your credit balance."
    documentation = DOCUMENTATION_URL
    icon = "Rabbit"
    name = "ScrapingRabbitAPIRequest"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="ScrapingRabbit API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        MessageTextInput(
            name="path",
            display_name="Path",
            info="The endpoint path from the ScrapingRabbit docs without /v1, such as /youtube/search.",
            value="/account/credits",
            required=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="params",
            display_name="Parameters",
            info="The endpoint's parameters as a JSON object with double quotes. Leave empty when there are none.",
            tool_mode=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for ScrapingRabbit to answer.",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Response", name="response", method="send_request"),
    ]

    async def send_request(self) -> Data:
        """Return the answer's ``data`` under ``result``, with its JSON as ``text``."""
        try:
            path = "/" + str(self.path or "").strip().strip("/")
            # Only plain path segments, so the request always stays on the API's own host.
            if not _PATH.fullmatch(path):
                msg = "Enter an endpoint path, such as /youtube/search."
                raise ScrapingRabbitAPIError(msg)
            data = await scrapingrabbit_request(
                path,
                api_key=self.api_key,
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
                params=self._parse_params(),
            )
        except ScrapingRabbitAPIError as exc:
            return await error_data(self, exc)

        # The answer stays under one key, because some endpoints return a ``text`` field of their own.
        result = Data(data={"result": data, "text": json.dumps(data, ensure_ascii=False)})
        self.status = result
        return result

    def _parse_params(self) -> dict:
        """Read the parameters input as a JSON object of plain values."""
        text = str(self.params or "").strip()
        if not text:
            return {}
        try:
            params = json.loads(text)
        except ValueError as exc:
            msg = f"Parameters must be a JSON object: {exc}"
            raise ScrapingRabbitAPIError(msg) from exc
        if not isinstance(params, dict) or any(isinstance(value, (dict, list)) for value in params.values()):
            msg = "Parameters must be a JSON object with plain values."
            raise ScrapingRabbitAPIError(msg)
        return params
