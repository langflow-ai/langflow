"""Call any Groundsocial endpoint by path."""

from __future__ import annotations

from typing import Any

from lfx.custom.custom_component.component import Component
from lfx.io import DictInput, FloatInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data

from lfx_bundles.groundsocial.groundsocial_common import (
    API_KEY_INFO,
    DEFAULT_TIMEOUT_SECONDS,
    GroundsocialAPIError,
    groundsocial_request,
)

ENDPOINTS_URL = "https://groundsocial.dev/docs/api"


def _query_params(value: Any) -> dict[str, Any]:
    """Turn the parameters input into a flat query dict of strings, numbers and booleans."""
    if value in (None, ""):
        return {}
    if hasattr(value, "data") and isinstance(value.data, dict):
        value = value.data
    if not isinstance(value, dict):
        msg = "Query parameters must be key/value pairs, such as sort=new and limit=25."
        raise GroundsocialAPIError(msg)
    params: dict[str, Any] = {}
    for name, item in value.items():
        if isinstance(item, bool):
            params[str(name)] = "true" if item else "false"
        elif isinstance(item, (str, int, float)):
            params[str(name)] = item
        elif isinstance(item, list) and all(isinstance(v, (str, int, float)) for v in item):
            params[str(name)] = ",".join(str(v) for v in item)
        elif item is not None:
            msg = f"Query parameter {name!r} must be a string, number, boolean or list of them."
            raise GroundsocialAPIError(msg)
    return params


class GroundsocialRequestComponent(Component):
    """Call any of Groundsocial's read endpoints by path."""

    display_name = "Groundsocial API Request"
    description = (
        "Call any Groundsocial endpoint by path: Reddit threads with comments, YouTube and TikTok transcripts, "
        "Amazon products, Google Maps, job boards and more than 500 others."
    )
    documentation = ENDPOINTS_URL
    icon = "Share2"
    name = "GroundsocialRequest"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Groundsocial API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        MessageTextInput(
            name="path",
            display_name="Endpoint Path",
            info=(
                "The endpoint path with its values filled in, such as /v1/reddit/posts/1y1u285 or "
                f"/v1/youtube/videos/dQw4w9WgXcQ/transcript. Every endpoint and its price: {ENDPOINTS_URL}"
            ),
            required=True,
            tool_mode=True,
        ),
        DictInput(
            name="params",
            display_name="Query Parameters",
            info="Optional query parameters, such as sort=new and limit=25.",
            is_list=True,
            tool_mode=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for Groundsocial to answer.",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Response", name="response", method="call_endpoint"),
    ]

    async def call_endpoint(self) -> Data:
        """Return the endpoint's JSON answer as one ``Data``."""
        try:
            body = await groundsocial_request(
                str(self.path or ""),
                api_key=self.api_key,
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
                params=_query_params(self.params),
            )
        except GroundsocialAPIError as exc:
            await logger.aerror(str(exc))
            self.status = str(exc)
            return Data(text=str(exc), data={"error": str(exc)})
        result = Data(data=body)
        self.status = result
        return result
