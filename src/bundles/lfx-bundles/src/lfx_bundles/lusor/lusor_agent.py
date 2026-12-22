"""Run an autonomous mobile agent task on a real phone with Lusor."""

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


class LusorAgentComponent(Component):
    """Run an autonomous mobile agent task, check status, or stop a session through Lusor."""

    display_name = "Lusor Agent"
    description = (
        "Run an autonomous mobile agent task on a real iPhone or Android phone, check status, or stop a session."
    )
    documentation = DOCUMENTATION_URL
    icon = "Lusor"
    name = "LusorAgent"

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
            options=["run", "status", "stop"],
            value="run",
            advanced=True,
            tool_mode=True,
        ),
        StrInput(
            name="task_id",
            display_name="Task ID",
            info="Required for status and stop operations.",
            advanced=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="prompt",
            display_name="Task Prompt",
            info="Natural-language task instructions for the mobile agent.",
            tool_mode=True,
        ),
        StrInput(
            name="schema_json",
            display_name="Output Schema (JSON)",
            info="Optional JSON Schema object describing the structured output.",
            advanced=True,
            tool_mode=True,
        ),
        IntInput(
            name="max_credits",
            display_name="Max Credits",
            info="Optional credit cap for this agent run.",
            advanced=True,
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
        Output(display_name="Agent Result", name="result", method="run_agent"),
    ]

    def run_agent(self) -> Data:
        """Run, inspect, or stop a Lusor agent task and return the response as a ``Data`` object."""
        operation = str(self.operation or "run").strip().lower()
        timeout = float(self.timeout_seconds or DEFAULT_TIMEOUT_SECONDS)
        workspace_id = str(self.workspace_id).strip() if self.workspace_id else None

        try:
            with LusorRestClient(
                api_key=self.api_key,
                base_url=self.base_url or DEFAULT_BASE_URL,
            ) as client:
                if operation == "status":
                    if not self.task_id:
                        msg = "task_id is required for agent status."
                        raise ValueError(msg)
                    result = client.agent_status(str(self.task_id), workspace_id=workspace_id)
                elif operation == "stop":
                    if not self.task_id:
                        msg = "task_id is required for stopping a session."
                        raise ValueError(msg)
                    result = client.stop_session(str(self.task_id), workspace_id=workspace_id)
                elif operation == "run":
                    prompt = str(self.prompt or "").strip()
                    if not prompt:
                        msg = "prompt is required to run an agent task."
                        raise ValueError(msg)
                    payload: dict[str, Any] = {"prompt": prompt}
                    schema = parse_optional_json(self.schema_json, "schema_json")
                    if schema is not None:
                        payload["schema"] = schema
                    if self.max_credits is not None and int(self.max_credits) > 0:
                        payload["maxCredits"] = int(self.max_credits)
                    if self.read_mode:
                        payload["read"] = str(self.read_mode)
                    if self.device:
                        payload["device"] = str(self.device).strip()
                    if workspace_id:
                        payload["workspaceId"] = workspace_id
                    result = client.agent(
                        payload,
                        wait=bool(self.wait),
                        timeout_seconds=timeout,
                        workspace_id=workspace_id,
                    )
                else:
                    msg = f"Unsupported agent operation {operation!r}."
                    raise ValueError(msg)
        except (LusorClientError, ValueError, TypeError) as exc:
            logger.error(str(exc))
            self.status = str(exc)
            return Data(data=error_payload(exc))

        text = result["data"] if isinstance(result.get("data"), str) else None
        output = Data(data=result_payload(result, text=text))
        self.status = output
        return output
