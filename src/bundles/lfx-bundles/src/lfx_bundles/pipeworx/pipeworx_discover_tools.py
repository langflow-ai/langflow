"""Search the Pipeworx tool catalog."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import FloatInput, IntInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame

from lfx_bundles.pipeworx.pipeworx_common import (
    API_KEY_INFO,
    DOCUMENTATION_URL,
    PipeworxAPIError,
    pipeworx_request,
)

MAX_LIMIT = 50
DEFAULT_TIMEOUT_SECONDS = 30.0


class PipeworxDiscoverToolsComponent(Component):
    """Find Pipeworx tools for a task and return one row per tool."""

    display_name = "Pipeworx Discover Tools"
    description = "Search the Pipeworx catalog of live-data tools by keyword. Works without a key."
    documentation = DOCUMENTATION_URL
    icon = "Plug"
    name = "PipeworxDiscoverTools"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Pipeworx API Key",
            info=API_KEY_INFO,
            required=False,
        ),
        MessageTextInput(
            name="query",
            display_name="Search Query",
            info="What you need a tool for, such as 'weather forecast' or 'SEC filings'.",
            required=True,
            tool_mode=True,
        ),
        IntInput(
            name="limit",
            display_name="Limit",
            info=f"The number of tools to return, from 1 to {MAX_LIMIT}.",
            value=10,
            advanced=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for Pipeworx to answer.",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Table", name="dataframe", method="discover_dataframe"),
    ]

    def discover(self) -> list[Data]:
        """Return one ``Data`` per tool, with the description as ``text``."""
        query = str(self.query or "").strip()
        if not query:
            error = "Enter a search query."
            self.status = error
            return [Data(text=error, data={"error": error})]
        limit = min(max(int(self.limit or 1), 1), MAX_LIMIT)
        try:
            body = pipeworx_request(
                "GET",
                "/tools",
                api_key=self.api_key,
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
                params={"q": query, "limit": limit},
            )
            tools = body.get("tools")
            if not isinstance(tools, list):
                msg = "Pipeworx returned a tool search response without a tools list."
                raise PipeworxAPIError(msg)
        except PipeworxAPIError as exc:
            logger.error(str(exc))
            self.status = str(exc)
            return [Data(text=str(exc), data={"error": str(exc)})]

        data = [
            Data(
                text=str(tool.get("description") or tool.get("name") or ""),
                data={
                    "name": tool.get("name"),
                    "pack": tool.get("pack"),
                    "description": tool.get("description"),
                    "inputSchema": tool.get("inputSchema"),
                },
            )
            for tool in tools
            if isinstance(tool, dict)
        ]
        self.status = data
        return data

    def discover_dataframe(self) -> DataFrame:
        return DataFrame(self.discover())
