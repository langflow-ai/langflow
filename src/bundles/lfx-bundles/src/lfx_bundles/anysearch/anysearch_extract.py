from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.inputs.inputs import IntInput, MessageTextInput, SecretStrInput
from lfx.io import Output
from lfx.schema.data import Data

from lfx_bundles.anysearch.anysearch_client import (
    DEFAULT_TIMEOUT,
    as_text,
)
from lfx_bundles.anysearch.anysearch_client import (
    extract as anysearch_extract,
)


class AnySearchExtractComponent(Component):
    """Extract the main text content of a URL with AnySearch ``POST /v1/extract``."""

    display_name = "AnySearch Extract"
    description = "Extract the main content of a web page using the AnySearch API."
    documentation = "https://anysearch.com"
    icon = "layout-template"
    name = "AnySearchExtract"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="AnySearch API Key",
            info=(
                "Optional. Leave empty to use anonymous access; also reads ANYSEARCH_API_KEY. "
                "When set, sent as Authorization: Bearer <key>."
            ),
            required=False,
        ),
        MessageTextInput(
            name="url",
            display_name="URL",
            info="Page URL to extract. Supports HTML/XHTML, plain text, JSON and Markdown pages.",
            required=True,
            tool_mode=True,
        ),
        IntInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="Request timeout in seconds.",
            value=int(DEFAULT_TIMEOUT),
            required=False,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Extracted Content", name="content", method="extract_content"),
    ]

    def _timeout(self) -> float:
        try:
            return float(getattr(self, "timeout", DEFAULT_TIMEOUT) or DEFAULT_TIMEOUT)
        except (TypeError, ValueError):
            return DEFAULT_TIMEOUT

    async def extract_content(self) -> Data:
        result, request_id = await anysearch_extract(
            as_text(getattr(self, "url", "")),
            api_key=getattr(self, "api_key", ""),
            timeout=self._timeout(),
        )
        self.status = (
            f"AnySearch extracted {len(result['content'])} character(s) from {result['url']} "
            f"(request_id={request_id or 'n/a'})"
        )
        return Data(
            data={"title": result["title"], "url": result["url"], "content": result["content"]},
            text_key="content",
        )
