"""Shared component implementation; each user-facing service has a named class."""

from __future__ import annotations

import asyncio
from typing import Any, ClassVar
from urllib.parse import urlsplit

from lfx.custom.custom_component.component import Component
from lfx.io import (
    BoolInput,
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

from lfx_acedatacloud.client import normalize, post_json
from lfx_acedatacloud.specs import FACE_PARAMETERS, FACE_PATHS, SERVICES, Field, Service

TRACE_QUERY_SERVICES = frozenset({"gpt_image", "midjourney", "veo"})
MAX_WAIT_SECONDS = 240
MAX_ACEMUSIC_PROMPT_LENGTH = 20_000
MIN_FACE_AGE = 10
MAX_FACE_AGE = 80


def _key(value: Any) -> str:
    if hasattr(value, "get_secret_value"):
        value = value.get_secret_value()
    return str(value or "").strip()


def _field_input(field: Field) -> Any:
    kwargs = {
        "name": field.name,
        "display_name": field.label,
        "required": field.required,
        "value": field.default,
    }
    if field.info:
        kwargs["info"] = field.info
    if field.options:
        return DropdownInput(**kwargs, options=list(field.options), combobox=field.name == "model")
    if field.kind == "multiline":
        return MultilineInput(**kwargs, tool_mode=True)
    if field.kind == "int":
        return IntInput(**kwargs)
    if field.kind == "bool":
        return BoolInput(**kwargs)
    if field.kind == "list":
        kwargs["value"] = list(field.default)
        return MessageTextInput(**kwargs, is_list=True, tool_mode=True)
    return MessageTextInput(**kwargs, tool_mode=True)


def generation_inputs(service_name: str) -> list[Any]:
    service = SERVICES[service_name]
    return [
        SecretStrInput(name="api_key", display_name="Ace Data Cloud API key", required=True),
        *(_field_input(field) for field in service.fields),
        DictInput(
            name="extra_parameters",
            display_name="Additional route parameters",
            value={"async": True} if service.task_path else {},
            advanced=True,
            info=(
                "Age needs age_infos, and gender needs gender_infos. "
                "Use the fields for the selected Face Transform action."
                if service_name == "face_transform"
                else "Only published fields for this action are accepted. Async media tasks default to true."
            ),
        ),
    ]


def task_inputs(service_name: str) -> list[Any]:
    service = SERVICES[service_name]
    inputs = [
        SecretStrInput(name="api_key", display_name="Ace Data Cloud API key", required=True),
        HandleInput(
            name="submitted_task",
            display_name="Submitted task",
            input_types=["Data", "JSON"],
            required=False,
            info=f"Connect the {service.display} generation result to query the same task.",
        ),
        MessageTextInput(
            name="task_id",
            display_name="Task ID",
            required=False,
            info="Or paste an existing task ID. No generation is performed by this component.",
        ),
    ]
    if service_name in TRACE_QUERY_SERVICES:
        inputs.append(
            MessageTextInput(
                name="trace_id",
                display_name="Trace ID",
                required=False,
                advanced=True,
                info="Use a trace ID from request history if the paid submission timed out before returning a task ID.",
            )
        )
    inputs.append(
        IntInput(
            name="wait_seconds",
            display_name="Wait up to seconds",
            value=0,
            advanced=True,
            info="0 makes one read-only query; at most 240 seconds queries only this task.",
        )
    )
    return inputs


def _face_payload(body: dict[str, Any], extra: dict[str, Any]) -> tuple[str, dict[str, Any], dict[str, str]]:
    action = body.pop("action", "keypoints")
    if action not in FACE_PATHS:
        msg = "Unsupported face action."
        raise ValueError(msg)

    parameters = {key: value for key, value in extra.items() if value is not None}
    if action in {"age", "gender"}:
        info_key = f"{action}_infos"
        if action in parameters:
            if info_key in parameters:
                msg = f"Use either {info_key} or the legacy {action} field."
                raise ValueError(msg)
            parameters[info_key] = [{action: parameters.pop(action)}]
        items = parameters.get(info_key)
        if not isinstance(items, list) or not items:
            msg = f"{info_key} must be a non-empty list of objects."
            raise ValueError(msg)
        for item in items:
            value = item.get(action) if isinstance(item, dict) else None
            if action == "age":
                if type(value) not in (int, float) or not MIN_FACE_AGE <= value <= MAX_FACE_AGE:
                    msg = "Each age_infos item needs a numeric age from 10 to 80."
                    raise ValueError(msg)
            else:
                if type(value) not in (int, float) or value not in (0, 1):
                    msg = "Each gender_infos item needs gender 0 or 1."
                    raise ValueError(msg)
                rect = item.get("face_rect")
                if rect is not None and (
                    not isinstance(rect, dict)
                    or set(rect) - {"x", "y", "width", "height"}
                    or any(type(coordinate) not in (int, float) for coordinate in rect.values())
                ):
                    msg = "face_rect must be an object with numeric x, y, width, or height values."
                    raise ValueError(msg)

    unsupported = set(parameters) - set(FACE_PARAMETERS[action])
    if unsupported:
        msg = f"Unsupported additional parameter for {action}: {min(unsupported)}."
        raise ValueError(msg)
    if action == "swap":
        if not body.get("source_image_url") or not body.get("target_image_url"):
            msg = "Face swap requires both source and target image URLs."
            raise ValueError(msg)
        body.pop("image_url", None)
    else:
        if not body.get("image_url"):
            msg = "Image URL is required for this face action."
            raise ValueError(msg)
        body.pop("source_image_url", None)
        body.pop("target_image_url", None)
    body.update(parameters)
    return FACE_PATHS[action], body, {}


def _validate_veo_payload(body: dict[str, Any]) -> None:
    action = body.get("action", "text2video")
    if action not in {"text2video", "image2video", "ingredients2video"}:
        msg = "Choose a supported Veo action."
        raise ValueError(msg)
    if action == "text2video" and not body.get("prompt"):
        msg = "Prompt is required for text-to-video."
        raise ValueError(msg)

    model = body.get("model")
    if action == "ingredients2video":
        # The public endpoint forces this model for reference-image mode.
        body["model"] = "veo31-fast-ingredients"
    elif model not in {"veo31-fast", "veo31", "veo3-fast", "veo3"}:
        msg = "Choose a supported Veo model for text or frame generation."
        raise ValueError(msg)

    images = body.pop("image_urls", [])
    if not isinstance(images, (list, tuple)):
        msg = "Reference image URLs must be a list."
        raise TypeError(msg)
    if any(not isinstance(image, str) for image in images):
        msg = "Each reference image must be an HTTP(S) URL."
        raise ValueError(msg)
    images = [image.strip() for image in images if image.strip()]
    maximum = {"text2video": 0, "image2video": 2, "ingredients2video": 3}[action]
    if action == "text2video" and images:
        msg = "Reference images are only accepted for image modes."
        raise ValueError(msg)
    if action != "text2video" and not 1 <= len(images) <= maximum:
        msg = f"Provide 1 to {maximum} reference image URLs."
        raise ValueError(msg)
    for image in images:
        try:
            parsed = urlsplit(image)
            valid = (
                parsed.scheme in {"http", "https"}
                and bool(parsed.hostname)
                and parsed.username is None
                and parsed.password is None
                and not any(char.isspace() for char in image)
            )
        except ValueError:
            valid = False
        if not valid:
            msg = "Each reference image must be an HTTP(S) URL without credentials."
            raise ValueError(msg)
    if images:
        body["image_urls"] = images

    aspect_ratio = body.get("aspect_ratio")
    if aspect_ratio is not None and aspect_ratio not in ("16:9", "9:16"):
        msg = "Choose a supported Veo aspect ratio."
        raise ValueError(msg)
    resolution = body.get("resolution")
    if resolution is not None and resolution not in ("1080p", "gif", "4k"):
        msg = "Choose a supported Veo resolution."
        raise ValueError(msg)
    if resolution == "4k" and (action != "text2video" or model != "veo31"):
        msg = "4K is only supported for text-to-video with veo31."
        raise ValueError(msg)


def _payload(service: Service, component: Component) -> tuple[str, dict[str, Any], dict[str, str]]:
    body = dict(service.fixed)
    for field in service.fields:
        value = getattr(component, field.name, field.default)
        if isinstance(value, str):
            value = value.strip()
        if field.required and (value is None or value == ""):
            msg = f"{field.label} is required."
            raise ValueError(msg)
        if value is not None and value not in ("", [], ()):
            body[field.name] = value
    extra = getattr(component, "extra_parameters", None) or {}
    if not isinstance(extra, dict):
        msg = "Additional route parameters must be an object."
        raise TypeError(msg)
    if service.name == "face_transform":
        return _face_payload(body, extra)
    unknown = set(extra) - set(service.advanced)
    if unknown:
        msg = f"Unsupported additional parameter: {min(unknown)}."
        raise ValueError(msg)
    if set(extra) & set(body):
        msg = "Additional parameters may not override a visible or fixed field."
        raise ValueError(msg)
    if service.name == "veo":
        extra = dict(extra)
        for field in ("async", "translation"):
            if extra.get(field) is None:
                continue
            value = extra[field]
            if isinstance(value, bool):
                pass
            elif type(value) is int and value in (0, 1):
                extra[field] = bool(value)
            elif isinstance(value, str) and value.strip().lower() in ("true", "false", "1", "0"):
                extra[field] = value.strip().lower() in ("true", "1")
            else:
                msg = f"{field.capitalize()} must be true or false."
                raise ValueError(msg)
        if extra.get("callback_url") is not None and not isinstance(extra["callback_url"], str):
            msg = "Callback URL must be a string."
            raise ValueError(msg)
    body.update({k: v for k, v in extra.items() if v is not None})
    path = service.path
    if service.name == "acemusic":
        if ("asset_id" in body or "asset_type" in body) and not (
            body.get("asset_id")
            and body.get("asset_type") in {"midi", "image", "video"}
            and body.get("model") == "acemusic-v1.1"
        ):
            msg = "Reference generation requires both an asset ID and type with acemusic-v1.1."
            raise ValueError(msg)
        if len(body["prompt"]) > MAX_ACEMUSIC_PROMPT_LENGTH:
            msg = "ACE Music accepts up to 20000 characters in a music idea."
            raise ValueError(msg)
        if body.get("model") not in {"acemusic-v1.1", "acemusic-v1"}:
            msg = "Choose a supported ACE Music model."
            raise ValueError(msg)
    if service.name == "veo":
        _validate_veo_payload(body)
    if service.prompt_as_content:
        body["content"] = [{"type": "text", "text": body.pop("prompt")}]
    if service.name == "google_search" and body.get("image_size") and body.get("type") != "images":
        msg = "Image size applies only to image search."
        raise ValueError(msg)
    headers = {}
    if service.fish_model_header:
        headers["model"] = str(body.pop("model"))
    for count_name in ("n", "count", "duration", "number", "page"):
        if count_name in body and isinstance(body[count_name], int) and body[count_name] <= 0:
            msg = f"{count_name} must be positive."
            raise ValueError(msg)
    return path, body, headers


class AceGenerationComponent(Component):
    """Base for one explicit service action. Subclasses set service_name."""

    service_name: str = ""
    outputs: ClassVar[list[Output]] = [Output(display_name="Result and task ID", name="result", method="run")]

    async def run(self) -> Data:
        service = SERVICES[self.service_name]
        path, body, headers = _payload(service, self)
        payload = await post_json(path, _key(self.api_key), body, headers=headers)
        return Data(data=normalize(payload, service=self.service_name))


class AceTaskComponent(Component):
    """Read only the submitted task ID; a workflow retry never generates media."""

    service_name: str = ""
    outputs: ClassVar[list[Output]] = [Output(display_name="Task result", name="result", method="run")]

    async def run(self) -> Data:
        service = SERVICES[self.service_name]
        if not service.task_path:
            msg = f"{service.display} has no async task endpoint."
            raise ValueError(msg)
        submitted = getattr(self, "submitted_task", None)
        linked = submitted.data if isinstance(submitted, Data) else submitted if isinstance(submitted, dict) else None
        if linked is not None and linked.get("service") != self.service_name:
            msg = "The connected task belongs to a different Ace Data Cloud service."
            raise ValueError(msg)
        task_id = str((linked or {}).get("task_id") or getattr(self, "task_id", "") or "").strip()
        if linked is not None and not task_id and linked.get("status") in {"succeeded", "failed"}:
            return Data(data=linked)
        trace_id = str(getattr(self, "trace_id", "") or "").strip() if self.service_name in TRACE_QUERY_SERVICES else ""
        if not task_id and not trace_id:
            msg = "Connect a submitted task or enter its task or trace ID."
            raise ValueError(msg)
        wait_seconds = int(getattr(self, "wait_seconds", 0) or 0)
        if not 0 <= wait_seconds <= MAX_WAIT_SECONDS:
            msg = "Wait seconds must be from 0 to 240."
            raise ValueError(msg)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait_seconds
        lookup = {"action": "retrieve", "id": task_id} if task_id else {"action": "retrieve", "trace_id": trace_id}
        result = normalize(
            {}, service=self.service_name, retrieved=True, requested_task_id=task_id, requested_trace_id=trace_id
        )
        while True:
            remaining = deadline - loop.time()
            if wait_seconds and remaining <= 0:
                return Data(data=result)
            if wait_seconds:
                try:
                    async with asyncio.timeout(remaining) as window:
                        payload = await post_json(service.task_path, _key(self.api_key), lookup)
                except TimeoutError:
                    if not window.expired():
                        raise
                    return Data(data=result)
            else:
                payload = await post_json(service.task_path, _key(self.api_key), lookup)
            resolved_id = task_id or (
                str(payload.get("id") or payload.get("task_id") or "") if isinstance(payload, dict) else ""
            )
            result = normalize(
                payload,
                service=self.service_name,
                retrieved=True,
                requested_task_id=resolved_id,
                requested_trace_id=trace_id,
            )
            if result["status"] != "pending" or not wait_seconds:
                return Data(data=result)
            remaining = deadline - loop.time()
            if remaining <= 0:
                return Data(data=result)
            await asyncio.sleep(min(5, remaining))
