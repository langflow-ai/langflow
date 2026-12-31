"""Project-scoped requests for Primitive Systems development jobs."""

from __future__ import annotations

import json
import re
from typing import Any

import httpx

BASE_URL = "https://primitivesystems.dev/v1/"
JOB = re.compile(r"[A-Za-z0-9_-]{1,128}")
VERSION = re.compile(r"ver_[a-f0-9]{32}")
RUN = re.compile(r"run_[a-f0-9]{32}")
PENDING = {"queued", "starting", "running", "retry_wait", "cancel_requested"}
TERMINAL = {"succeeded", "failed", "cancelled", "timed_out"}
UNCERTAIN = "Check Runs before retrying the same input and request key."


class PrimitiveError(ValueError):
    """A diagnostic that does not echo request or response content."""


def client(api_key: Any, project: str) -> httpx.AsyncClient:
    token = api_key.get_secret_value() if hasattr(api_key, "get_secret_value") else api_key
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{16,256}", token):
        msg = "Provide a Primitive development key."
        raise PrimitiveError(msg)
    if not re.fullmatch(r"prj_[a-f0-9]{32}", project):
        msg = "Provide a Primitive project ID."
        raise PrimitiveError(msg)
    return httpx.AsyncClient(
        base_url=BASE_URL,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        timeout=8,
        follow_redirects=False,
        trust_env=False,
    )


async def request(api: httpx.AsyncClient, path: str, *, payload: bytes | None = None, key: str = "") -> dict[str, Any]:
    hint = f" {UNCERTAIN}" if payload is not None else ""
    try:
        if payload is None:
            response = await api.get(path)
            expected = httpx.codes.OK
        else:
            headers = {"Content-Type": "application/json", "Idempotency-Key": key}
            response = await api.post(path, headers=headers, content=payload)
            expected = httpx.codes.ACCEPTED
        if response.status_code != expected:
            msg = f"Primitive returned HTTP {response.status_code}.{hint}"
            raise PrimitiveError(msg)
        data = response.json()
    except (httpx.HTTPError, json.JSONDecodeError, UnicodeError, RecursionError):
        msg = f"Could not confirm the Primitive response.{hint}"
        raise PrimitiveError(msg) from None
    if not isinstance(data, dict):
        msg = f"Expected a JSON object from Primitive.{hint}"
        raise PrimitiveError(msg)
    return data


async def check_project(api: httpx.AsyncClient, project: str, *, submit: bool = False) -> None:
    me = await request(api, "me")
    scopes = me.get("scopes")
    if (
        me.get("projectId") != project
        or me.get("environment") != "development"
        or not isinstance(scopes, list)
        or "read" not in scopes
        or (submit and "run" not in scopes)
    ):
        msg = "Check the development project and API key scopes."
        raise PrimitiveError(msg)


def validate_run(run: dict[str, Any], job: str, version: str) -> None:
    if (
        not isinstance(run.get("id"), str)
        or not RUN.fullmatch(run["id"])
        or run.get("job") != job
        or run.get("versionId") != version
        or not isinstance(run.get("status"), str)
        or run["status"] not in PENDING | TERMINAL
    ):
        msg = f"Unexpected Primitive receipt. {UNCERTAIN}"
        raise PrimitiveError(msg)
