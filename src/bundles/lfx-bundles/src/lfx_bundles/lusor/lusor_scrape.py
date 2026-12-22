"""Scrape a mobile app screen or HTTPS URL on a real phone with Lusor."""

from __future__ import annotations

from typing import Any

from lfx.custom.custom_component.component import Component
from lfx.io import BoolInput, DropdownInput, IntInput, MessageTextInput, Output, SecretStrInput, StrInput
from lfx.log.logger import logger
from lfx.schema.data import Data

from lfx_bundles.lusor.lusor_common import (
    API_KEY_INFO,
    DEFAULT_BASE_URL,
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    LusorClientError,
    LusorRestClient,
    error_payload,
    parse_optional_json,
    result_payload,
)


class LusorScrapeComponent(Component):
    """Open an ``app://`` screen or HTTPS URL on a real phone and extract data."""

    display_name = "Lusor Scrape"
    description = "Open an app:// screen or HTTPS URL on a real iPhone or Android phone and extract structured data."
    documentation = DOCUMENTATION_URL
    icon = "Lusor"
    name = "LusorScrape"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Lusor API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        MessageTextInput(
            name="url",
            display_name="URL or App Address",
            info="Target app:// screen address (for example app://settings/general/about) or HTTPS URL.",
            required=True,
            tool_mode=True,
        ),
        StrInput(
            name="app",
            display_name="App",
            info="Optional app name, package ID, or bundle ID.",
            advanced=True,
            tool_mode=True,
        ),
        StrInput(
            name="formats_json",
            display_name="Formats (JSON)",
            info='Optional JSON array of formats such as ["markdown"] or [{"type":"json","schema":{}}].',
            advanced=True,
            tool_mode=True,
        ),
        DropdownInput(
            name="read_mode",
            display_name="Read Mode",
            options=["hybrid", "screen"],
            value="hybrid",
            advanced=True,
        ),
        StrInput(
            name="device",
            display_name="Device ID",
            info="Target phone ID. Optional when the workspace has one phone.",
            advanced=True,
            tool_mode=True,
        ),
        StrInput(
            name="workspace_id",
            display_name="Workspace ID",
            info="Optional workspace ID override.",
            advanced=True,
        ),
        BoolInput(
            name="wait",
            display_name="Wait for Completion",
            value=True,
            advanced=True,
        ),
        IntInput(
            name="timeout_seconds",
            display_name="Timeout (seconds)",
            value=int(DEFAULT_TIMEOUT_SECONDS),
            advanced=True,
        ),
        StrInput(
            name="base_url",
            display_name="Base URL",
            value=DEFAULT_BASE_URL,
            info="Must use https://, or http:// strictly on loopback.",
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Scrape Result", name="result", method="run_scrape"),
    ]

    def run_scrape(self) -> Data:
        """Run a Lusor scrape task and return the response as a ``Data`` object."""
        try:
            url = str(self.url or "").strip()
            if not url:
                msg = "Enter a URL or app:// screen address to scrape."
                raise ValueError(msg)
            payload: dict[str, Any] = {"url": url}
            if self.app:
                payload["app"] = str(self.app).strip()
            formats = parse_optional_json(self.formats_json, "formats_json")
            if formats is not None:
                payload["formats"] = formats
            if self.read_mode:
                payload["read"] = str(self.read_mode)
            if self.device:
                payload["device"] = str(self.device).strip()
            workspace_id = str(self.workspace_id).strip() if self.workspace_id else None
            if workspace_id:
                payload["workspaceId"] = workspace_id

            with LusorRestClient(
                api_key=self.api_key,
                base_url=self.base_url or DEFAULT_BASE_URL,
            ) as client:
                result = client.scrape(
                    payload,
                    wait=bool(self.wait),
                    timeout_seconds=float(self.timeout_seconds or DEFAULT_TIMEOUT_SECONDS),
                    workspace_id=workspace_id,
                )
        except (LusorClientError, ValueError, TypeError) as exc:
            logger.error(str(exc))
            self.status = str(exc)
            return Data(data=error_payload(exc))

        markdown: str | None = None
        inner = result.get("data")
        if isinstance(inner, dict) and isinstance(inner.get("markdown"), str):
            markdown = inner["markdown"]
        output = Data(data=result_payload(result, text=markdown))
        self.status = output
        return output
