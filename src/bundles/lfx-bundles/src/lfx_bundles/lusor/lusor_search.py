"""Search TikTok, Instagram, or YouTube inside the real mobile app with Lusor."""

from __future__ import annotations

from typing import Any

from lfx.custom.custom_component.component import Component
from lfx.io import BoolInput, DropdownInput, IntInput, MessageTextInput, Output, SecretStrInput, StrInput
from lfx.log.logger import logger
from lfx.schema.data import Data

from lfx_bundles.lusor.lusor_common import (
    API_KEY_INFO,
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
    """Search TikTok, Instagram, or YouTube inside the mobile app, or check search status by task ID."""

    display_name = "Lusor Search"
    description = (
        "Search TikTok, Instagram, or YouTube inside the real mobile app and extract video captions and transcripts, "
        "or check an existing search task by task ID."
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
        DropdownInput(
            name="operation",
            display_name="Operation",
            options=["search", "status"],
            value="search",
            advanced=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="task_id",
            display_name="Task ID",
            value="",
            info="Existing search task ID when Operation is status.",
            advanced=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="query",
            display_name="Search Query",
            info="Query to search inside the mobile video app. Required when Operation is search.",
            required=False,
            tool_mode=True,
        ),
        DropdownInput(
            name="app",
            display_name="App",
            options=SEARCH_APPS,
            value="tiktok",
            required=False,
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
    ]

    outputs = [
        Output(display_name="Search Result", name="result", method="run_search"),
    ]

    def run_search(self) -> Data:
        """Run a Lusor mobile app search task or check status by task_id and return a ``Data`` object."""
        operation = str(self.operation or "search").strip().lower()
        workspace_id = str(self.workspace_id).strip() if self.workspace_id else None

        try:
            timeout = float(self.timeout_seconds if self.timeout_seconds is not None else DEFAULT_TIMEOUT_SECONDS)
            with LusorRestClient(
                api_key=self.api_key,
                base_url=None,
            ) as client:
                if operation == "status":
                    task_id = str(self.task_id or "").strip()
                    if not task_id:
                        msg = "task_id is required for search status."
                        raise ValueError(msg)
                    result = client.search_status(
                        task_id,
                        wait=bool(self.wait),
                        timeout_seconds=timeout,
                        workspace_id=workspace_id,
                    )
                elif operation == "search":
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
                        payload["format"] = (
                            parse_optional_json(raw_fmt, "format_json") if raw_fmt.startswith("{") else raw_fmt
                        )
                    if self.read_mode:
                        payload["read"] = str(self.read_mode)
                    if self.device:
                        payload["device"] = str(self.device).strip()
                    if workspace_id:
                        payload["workspaceId"] = workspace_id
                    result = client.search(
                        payload,
                        wait=bool(self.wait),
                        timeout_seconds=timeout,
                        workspace_id=workspace_id,
                    )
                else:
                    msg = f"Unsupported search operation {operation!r}."
                    raise ValueError(msg)
        except (LusorClientError, ValueError, TypeError) as exc:
            logger.error(str(exc))
            self.status = str(exc)
            return Data(data=error_payload(exc))

        output = Data(data=result_payload(result))
        self.status = output
        return output
