"""Run multi-turn mobile interactions with Lusor."""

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


class LusorInteractComponent(Component):
    """Run multi-turn interactions using prompt, JavaScript page.* code, or 0-based direct actions."""

    display_name = "Lusor Interact"
    description = (
        "Run multi-turn mobile interactions using prompt, code, or 0-based direct targeting (ref, selector, or x/y)."
    )
    documentation = DOCUMENTATION_URL
    icon = "Lusor"
    name = "LusorInteract"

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
            options=["start", "continue", "status", "stop"],
            value="start",
            required=True,
            tool_mode=True,
        ),
        StrInput(
            name="task_id",
            display_name="Task ID",
            info="Required for continue, status, and stop operations.",
            advanced=True,
            tool_mode=True,
        ),
        StrInput(
            name="url",
            display_name="URL or App Address",
            info="Optional starting app:// address or URL.",
            advanced=True,
            tool_mode=True,
        ),
        StrInput(
            name="app",
            display_name="App",
            advanced=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="prompt",
            display_name="Prompt",
            info="Natural-language instruction for this turn.",
            tool_mode=True,
        ),
        StrInput(
            name="script_code",
            display_name="Script Code",
            info="JavaScript page.* script for this turn.",
            advanced=True,
            tool_mode=True,
        ),
        StrInput(
            name="direct_json",
            display_name="Direct Actions (JSON)",
            info=(
                "JSON action object or array using 0-based refs ({ref, seq}), "
                "0-based selectors ({text|desc|res, index}), or {x, y}."
            ),
            advanced=True,
            tool_mode=True,
        ),
        DropdownInput(
            name="read_mode",
            display_name="Read Mode",
            options=["hybrid", "tree", "screen"],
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
        Output(display_name="Interact Result", name="result", method="run_interact"),
    ]

    def _build_turn_payload(self, workspace_id: str | None) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if self.prompt:
            payload["prompt"] = str(self.prompt)
        if self.script_code:
            payload["code"] = str(self.script_code)
        direct = parse_optional_json(self.direct_json, "direct_json")
        if direct is not None:
            payload["direct"] = direct
        if self.read_mode:
            payload["read"] = str(self.read_mode)
        if workspace_id:
            payload["workspaceId"] = workspace_id
        return payload

    def run_interact(self) -> Data:
        """Execute a Lusor interact operation and return the response as a ``Data`` object."""
        operation = str(self.operation or "start").strip().lower()
        timeout = float(self.timeout_seconds or DEFAULT_TIMEOUT_SECONDS)
        workspace_id = str(self.workspace_id).strip() if self.workspace_id else None

        try:
            with LusorRestClient(
                api_key=self.api_key,
                base_url=self.base_url or DEFAULT_BASE_URL,
            ) as client:
                if operation == "status":
                    if not self.task_id:
                        msg = "task_id is required for interact status."
                        raise ValueError(msg)
                    result = client.interact_status(str(self.task_id), workspace_id=workspace_id)
                elif operation == "stop":
                    if not self.task_id:
                        msg = "task_id is required for interact stop."
                        raise ValueError(msg)
                    result = client.interact_stop(str(self.task_id))
                elif operation == "continue":
                    if not self.task_id:
                        msg = "task_id is required for interact continue."
                        raise ValueError(msg)
                    payload = self._build_turn_payload(workspace_id)
                    result = client.interact_continue(
                        str(self.task_id),
                        payload,
                        wait=bool(self.wait),
                        timeout_seconds=timeout,
                        workspace_id=workspace_id,
                    )
                elif operation == "start":
                    payload = self._build_turn_payload(workspace_id)
                    if self.url:
                        payload["url"] = str(self.url).strip()
                    if self.app:
                        payload["app"] = str(self.app).strip()
                    if self.device:
                        payload["device"] = str(self.device).strip()
                    result = client.interact_start(
                        payload,
                        wait=bool(self.wait),
                        timeout_seconds=timeout,
                        workspace_id=workspace_id,
                    )
                else:
                    msg = f"Unsupported interact operation {operation!r}."
                    raise ValueError(msg)
        except (LusorClientError, ValueError, TypeError) as exc:
            logger.error(str(exc))
            self.status = str(exc)
            return Data(data=error_payload(exc))

        output = Data(data=result_payload(result))
        self.status = output
        return output
