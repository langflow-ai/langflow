"""Search TikTok, Instagram, or YouTube inside the real mobile app with Lusor."""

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

SEARCH_APPS = ["tiktok", "instagram", "youtube"]


class LusorSearchComponent(Component):
    """Search TikTok, Instagram, or YouTube inside the mobile app through Lusor."""

    display_name = "Lusor Search"
    description = (
        "Search TikTok, Instagram, or YouTube inside the real mobile app and extract video captions and transcripts."
    )
    documentation = DOCUMENTATION_URL
    icon = "Lusor"
    name = "LusorSearch"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Lusor API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        MessageTextInput(
            name="query",
            display_name="Search Query",
            info="Query to search inside the mobile video app.",
            required=True,
            tool_mode=True,
        ),
        DropdownInput(
            name="app",
            display_name="App",
            options=SEARCH_APPS,
            value="tiktok",
            required=True,
            tool_mode=True,
        ),
        IntInput(
            name="limit",
            display_name="Video Limit",
            value=3,
            advanced=True,
            tool_mode=True,
        ),
        StrInput(
            name="format_json",
            display_name="Format",
            info="Optional format string or JSON object.",
            advanced=True,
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
            advanced=True,
            tool_mode=True,
        ),
        StrInput(
            name="workspace_id",
            display_name="Workspace ID",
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
        Output(display_name="Search Result", name="result", method="run_search"),
    ]

    def run_search(self) -> Data:
        """Run a Lusor mobile app search task and return the response as a ``Data`` object."""
        try:
            query = str(self.query or "").strip()
            if not query:
                msg = "Enter a search query."
                raise ValueError(msg)
            app = str(self.app or "").strip().lower()
            if app not in SEARCH_APPS:
                msg = f"Choose an app from: {', '.join(SEARCH_APPS)}; got {app!r}."
                raise ValueError(msg)
            payload: dict[str, Any] = {"query": query, "app": app}
            if self.limit is not None and int(self.limit) > 0:
                payload["limit"] = int(self.limit)
            if self.format_json:
                raw_fmt = str(self.format_json).strip()
                payload["format"] = parse_optional_json(raw_fmt, "format_json") if raw_fmt.startswith("{") else raw_fmt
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
                result = client.search(
                    payload,
                    wait=bool(self.wait),
                    timeout_seconds=float(self.timeout_seconds or DEFAULT_TIMEOUT_SECONDS),
                    workspace_id=workspace_id,
                )
        except (LusorClientError, ValueError, TypeError) as exc:
            logger.error(str(exc))
            self.status = str(exc)
            return Data(data=error_payload(exc))

        output = Data(data=result_payload(result))
        self.status = output
        return output
