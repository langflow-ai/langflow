"""One-request Hailuo client and conservative task normalization."""

from __future__ import annotations

import json
import re
from typing import Any

import httpx

API_BASE = "https://api.acedata.cloud"
_FAILED = {"failed", "error", "cancelled", "canceled", "rejected"}
_DONE = {"complete", "completed", "succeeded", "succeed", "success", "finished"}
_PRIVATE_KEYS = {
    "request",
    "request_body",
    "user_id",
    "actor_user_id",
    "credential_id",
    "authorization_id",
    "application_id",
    "api_key",
    "access_token",
    "refresh_token",
    "authorization",
    "headers",
    "supplier",
    "supplier_id",
    "provider_route",
    "upstream",
    "upstream_model",
    "actual_model",
    "secret",
}


class AceAPIError(RuntimeError):
    """Public error without credentials or raw service payloads."""


async def post_json(
    path: str, key: str, body: dict[str, Any], *, headers: dict[str, str] | None = None
) -> dict[str, Any] | list[Any]:
    """Send a single request to a fixed Hailuo route."""
    if not key or not key.strip():
        msg = "Enter an Ace Data Cloud application API key."
        raise AceAPIError(msg)
    if path not in {"/hailuo/videos", "/hailuo/tasks"}:
        msg = "Invalid Hailuo route."
        raise ValueError(msg)
    request_headers = {"Authorization": f"Bearer {key.strip()}"}
    if headers:
        request_headers.update(headers)
    try:
        async with httpx.AsyncClient(
            base_url=API_BASE, timeout=httpx.Timeout(75, connect=10), follow_redirects=False
        ) as client:
            response = await client.post(path, json=body, headers=request_headers)
        response.raise_for_status()
        payload = response.json()
    except httpx.HTTPStatusError as exc:
        msg = (
            f"Ace Data Cloud HTTP {exc.response.status_code}. "
            "Check access, parameters, and request history before submitting again."
        )
        raise AceAPIError(msg) from None
    except (httpx.RequestError, json.JSONDecodeError):
        msg = "Ace Data Cloud response was unavailable. Check request history before submitting again."
        raise AceAPIError(msg) from None
    if not isinstance(payload, (dict, list)):
        msg = "Ace Data Cloud returned an unexpected response. Check request history."
        raise AceAPIError(msg)
    return payload


def scrub(value: Any) -> Any:
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if key.lower() in _PRIVATE_KEYS or re.search(
                r"(^internal(?:_|$)|supplier|upstream|(?:^|_)secret(?:_|$))", key, re.IGNORECASE
            ):
                continue
            if key.lower() == "error" and item:
                result[key] = {"message": "Task failed; inspect its task or trace ID in request history."}
            else:
                result[key] = scrub(item)
        return result
    if isinstance(value, list):
        return [scrub(item) for item in value]
    return value


def normalize(
    body: dict[str, Any] | list[Any],
    *,
    service: str,
    retrieved: bool = False,
    requested_task_id: str = "",
    requested_trace_id: str = "",
) -> dict[str, Any]:
    """Do not treat a preview or a terminal empty response as delivered media."""
    if service != "hailuo":
        msg = "Unsupported service."
        raise ValueError(msg)
    if retrieved and requested_task_id:
        returned_id = body.get("id") if isinstance(body, dict) else None
        if not isinstance(returned_id, str) or returned_id.strip() != requested_task_id:
            msg = "The Hailuo response did not match the requested task ID."
            raise AceAPIError(msg)
    nested = body.get("task") if isinstance(body, dict) else None
    task_id = requested_task_id or str(
        (body.get("task_id") if isinstance(body, dict) else None)
        or (nested.get("id") if isinstance(nested, dict) else "")
        or ""
    )
    response = body.get("response", body) if retrieved and isinstance(body, dict) else body
    if isinstance(response, str):
        try:
            response = json.loads(response)
        except json.JSONDecodeError:
            response = {}
    states: list[str] = []
    failed = False

    def visit(node: Any) -> None:
        nonlocal failed
        if isinstance(node, dict):
            if node.get("success") is False or node.get("error"):
                failed = True
            for key, value in node.items():
                if key in {"state", "status"} and isinstance(value, str):
                    states.append(value.lower())
                elif key in {"data", "content", "task"}:
                    visit(value)
        elif isinstance(node, list):
            for item in node:
                visit(item)

    visit(response)
    if retrieved and isinstance(body, dict):
        visit({key: value for key, value in body.items() if key != "response"})
    failed = failed or any(state in _FAILED for state in states)
    safe = scrub(response)

    def video_urls(node: Any) -> list[str]:
        if isinstance(node, dict):
            urls = []
            for key, value in node.items():
                if key == "video_url" and isinstance(value, str) and value.startswith("https://"):
                    urls.append(value)
                elif isinstance(value, (dict, list)):
                    urls.extend(video_urls(value))
            return urls
        if isinstance(node, list):
            return [url for item in node for url in video_urls(item)]
        return []

    def hide_videos(node: Any) -> Any:
        if isinstance(node, dict):
            return {key: hide_videos(value) for key, value in node.items() if key != "video_url"}
        if isinstance(node, list):
            return [hide_videos(item) for item in node]
        return node

    urls = list(dict.fromkeys(video_urls(safe)))
    unfinished = retrieved and isinstance(body, dict) and "finished_at" in body and body["finished_at"] is None
    terminal_record = retrieved and isinstance(body, dict) and "finished_at" in body and body["finished_at"] is not None
    completed_by_state = bool(states) and all(state in _DONE for state in states)
    if failed:
        status = "failed"
    elif unfinished:
        status = "pending"
    elif states and not completed_by_state:
        status = "incomplete" if terminal_record else "pending"
    elif retrieved and not terminal_record and not completed_by_state:
        status = "pending"
    elif urls:
        status = "succeeded"
    elif terminal_record or completed_by_state or not task_id:
        status = "incomplete"
    else:
        status = "pending"
    if status != "succeeded":
        safe = hide_videos(safe)
        urls = []
    trace_id = body.get("trace_id", "") if isinstance(body, dict) else ""
    return {
        "service": service,
        "status": status,
        "success": status == "succeeded",
        "task_id": task_id,
        "trace_id": str(trace_id or requested_trace_id),
        "media_urls": urls,
        "result": safe,
    }
