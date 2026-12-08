"""Hailuo components: one submission and original-task retrieval."""

from __future__ import annotations

import asyncio
from typing import Any, ClassVar

from lfx.custom.custom_component.component import Component
from lfx.io import (
    DictInput,
    DropdownInput,
    HandleInput,
    IntInput,
    MessageTextInput,
    MultilineInput,
    Output,
    SecretStrInput,
)
from lfx.schema.data import Data

from lfx_acedatacloud_hailuo.client import normalize, post_json
from lfx_acedatacloud_hailuo.specs import SERVICES, Service

MAX_WAIT_SECONDS = 240


def _key(value: Any) -> str:
    if hasattr(value, "get_secret_value"):
        value = value.get_secret_value()
    return str(value or "").strip()


def generation_inputs(service_name: str) -> list[Any]:
    if service_name != "hailuo":
        msg = "Unsupported service."
        raise ValueError(msg)
    return [
        SecretStrInput(name="api_key", display_name="Ace Data Cloud API key", required=True),
        MultilineInput(name="prompt", display_name="Prompt", required=True, tool_mode=True),
        DropdownInput(
            name="model",
            display_name="Model",
            value="minimax-t2v",
            options=["minimax-t2v", "minimax-i2v", "minimax-i2v-director"],
        ),
        MessageTextInput(name="first_image_url", display_name="First image URL", tool_mode=True),
        DictInput(
            name="extra_parameters",
            display_name="Additional route parameters",
            value={"async": True},
            advanced=True,
            info="Only callback_url and async are accepted.",
        ),
    ]


def task_inputs(service_name: str) -> list[Any]:
    service = SERVICES[service_name]
    return [
        SecretStrInput(name="api_key", display_name="Ace Data Cloud API key", required=True),
        HandleInput(
            name="submitted_task",
            display_name="Submitted task",
            input_types=["Data", "JSON"],
            required=False,
            info=f"Connect the {service.display} generation result.",
        ),
        MessageTextInput(
            name="task_id",
            display_name="Task ID",
            required=False,
            info="Or enter the original task ID; no generation is performed.",
        ),
        IntInput(
            name="wait_seconds",
            display_name="Wait up to seconds",
            value=0,
            advanced=True,
            info="0 makes one query; at most 240 seconds queries only this task.",
        ),
    ]


def _payload(service: Service, component: Component) -> tuple[str, dict[str, Any], dict[str, str]]:
    body = dict(service.fixed)
    for field in service.fields:
        value = getattr(component, field.name, field.default)
        if isinstance(value, str):
            value = value.strip()
        if field.required and (value is None or value == ""):
            msg = f"{field.label} is required."
            raise ValueError(msg)
        if value is not None and value != "":
            body[field.name] = value
    extra = getattr(component, "extra_parameters", None) or {}
    if not isinstance(extra, dict):
        msg = "Additional route parameters must be an object."
        raise TypeError(msg)
    unknown = set(extra) - set(service.advanced)
    if unknown:
        msg = f"Unsupported additional parameter: {min(unknown)}."
        raise ValueError(msg)
    if set(extra) & set(body):
        msg = "Additional parameters may not override a visible or fixed field."
        raise ValueError(msg)
    extra = dict(extra)
    if extra.get("async") is not None:
        value = extra["async"]
        if isinstance(value, bool):
            pass
        elif type(value) is int and value in (0, 1):
            extra["async"] = bool(value)
        elif isinstance(value, str) and value.strip().lower() in ("true", "false", "1", "0"):
            extra["async"] = value.strip().lower() in ("true", "1")
        else:
            msg = "Async must be true or false."
            raise ValueError(msg)
    if extra.get("callback_url") is not None and not isinstance(extra["callback_url"], str):
        msg = "Callback URL must be a string."
        raise ValueError(msg)
    body.update({k: v for k, v in extra.items() if v is not None})
    if body.get("model") not in {"minimax-t2v", "minimax-i2v", "minimax-i2v-director"}:
        msg = "Choose a supported Hailuo model."
        raise ValueError(msg)
    if body["model"] in {"minimax-i2v", "minimax-i2v-director"} and not body.get("first_image_url"):
        msg = "First image URL is required for image-to-video."
        raise ValueError(msg)
    return service.path, body, {}


class AceGenerationComponent(Component):
    """Submit the documented action once, without automatic retries."""

    service_name: str = ""
    outputs: ClassVar[list[Output]] = [Output(display_name="Result and task ID", name="result", method="run")]

    async def run(self) -> Data:
        path, body, headers = _payload(SERVICES[self.service_name], self)
        payload = await post_json(path, _key(self.api_key), body, headers=headers)
        return Data(data=normalize(payload, service=self.service_name))


class AceTaskComponent(Component):
    """Read the original task without submitting another generation."""

    service_name: str = ""
    outputs: ClassVar[list[Output]] = [Output(display_name="Task result", name="result", method="run")]

    async def run(self) -> Data:
        service = SERVICES[self.service_name]
        submitted = getattr(self, "submitted_task", None)
        linked = submitted.data if isinstance(submitted, Data) else submitted if isinstance(submitted, dict) else None
        if linked is not None and linked.get("service") != self.service_name:
            msg = "The connected task belongs to a different Ace Data Cloud service."
            raise ValueError(msg)
        task_id = str((linked or {}).get("task_id") or getattr(self, "task_id", "") or "").strip()
        if linked is not None and not task_id and linked.get("status") in {"succeeded", "failed"}:
            return Data(data=linked)
        if not task_id:
            msg = "Connect a submitted task or enter its task ID."
            raise ValueError(msg)
        wait_seconds = int(getattr(self, "wait_seconds", 0) or 0)
        if not 0 <= wait_seconds <= MAX_WAIT_SECONDS:
            msg = "Wait seconds must be from 0 to 240."
            raise ValueError(msg)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait_seconds
        result = {
            "service": self.service_name,
            "status": "pending",
            "success": False,
            "task_id": task_id,
            "trace_id": "",
            "media_urls": [],
            "result": {},
        }
        while True:
            lookup = {"action": "retrieve", "id": task_id}
            if wait_seconds:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    return Data(data=result)
                try:
                    payload = await asyncio.wait_for(
                        post_json(service.task_path, _key(self.api_key), lookup), timeout=remaining
                    )
                except TimeoutError:
                    return Data(data=result)
            else:
                payload = await post_json(service.task_path, _key(self.api_key), lookup)
            result = normalize(payload, service=self.service_name, retrieved=True, requested_task_id=task_id)
            if result["status"] != "pending" or loop.time() >= deadline:
                return Data(data=result)
            await asyncio.sleep(min(5, max(0, deadline - loop.time())))
