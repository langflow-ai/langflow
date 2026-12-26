"""Exercise saved-receipt handoff and tool calls with an in-memory HTTP transport."""

from __future__ import annotations

import json
from unittest.mock import patch

import httpx
import pytest
from lfx.schema.data import Data
from lfx_bundles.primitive import PrimitiveRunStatusComponent, PrimitiveSubmitJobComponent
from lfx_bundles.primitive.primitive_common import PrimitiveError

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]
PROJECT = "prj_" + "a" * 32
VERSION = "ver_" + "b" * 32
RUN = "run_" + "c" * 32
KEY = "unit-test-placeholder"  # pragma: allowlist secret
INPUT = {"seed": 41, "stock": 300}
RECEIPT = {"project_id": PROJECT, "job": "inventory", "version_id": VERSION, "run_id": RUN}


@pytest.fixture
def service():
    calls = []
    me = {"environment": "development", "projectId": PROJECT, "scopes": ["read", "run"]}
    run = {"id": RUN, "job": "inventory", "versionId": VERSION, "status": "queued"}
    replies = {
        "GET /v1/me": me,
        "GET /v1/jobs": {"items": [{"name": "inventory", "activeVersionId": VERSION}]},
        "POST /v1/jobs/inventory/runs": run,
        f"GET /v1/runs/{RUN}": {**run, "status": "succeeded", "output": {"units": 17}},
    }

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "primitivesystems.dev"
        assert request.url.scheme == "https"
        assert request.headers["Authorization"] == f"Bearer {KEY}"
        calls.append(request)
        reply = replies[f"{request.method} {request.url.path}"]
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, httpx.Response):
            return reply
        return httpx.Response(202 if request.method == "POST" else 200, json=reply)

    client = httpx.AsyncClient
    with patch("httpx.AsyncClient", lambda **kwargs: client(transport=httpx.MockTransport(handle), **kwargs)):
        yield replies, calls


def submitter(**changes):
    component = PrimitiveSubmitJobComponent()
    component.set(
        **{
            "api_key": KEY,
            "project_id": PROJECT,
            "version_id": VERSION,
            "job_name": "inventory",
            "request_key": "stock/week-10",
            "job_input": json.dumps(INPUT),
            "approved": True,
            **changes,
        }
    )
    return component


def reader(receipt=RECEIPT, **changes):
    component = PrimitiveRunStatusComponent()
    component.set(api_key=KEY, project_id=PROJECT, saved_receipt=Data(data=receipt), **changes)
    return component


async def test_restored_dictionary_is_checked_before_reading_run(service):
    replies, calls = service
    replies["GET /v1/me"]["scopes"] = ["read"]
    saved = json.loads(json.dumps(RECEIPT))
    component = PrimitiveRunStatusComponent()
    component.set(api_key=KEY, project_id=PROJECT, saved_receipt={**saved, "project_id": "other"})
    with pytest.raises(PrimitiveError, match="receipt"):
        await component.check_run()
    assert not calls

    component.set(saved_receipt=saved)
    result = await component.check_run()
    assert result.data == {"status": "succeeded", "pending": False, "has_inline_output": True}
    assert [(call.method, call.url.path) for call in calls] == [("GET", "/v1/me"), ("GET", f"/v1/runs/{RUN}")]


async def test_only_status_can_be_called_as_a_tool(service):
    replies, calls = service
    submit = submitter()
    assert await submit.to_toolkit() == []
    receipt = await submit.submit_job()
    assert receipt.data == RECEIPT
    post = calls[-1]
    assert post.headers["Idempotency-Key"] == "stock/week-10"
    assert json.loads(post.content) == {"input": INPUT}

    # A later conversation gets a fresh component, a read key and a stored JSON receipt.
    replies["GET /v1/me"]["scopes"] = ["read"]
    saved = json.loads(json.dumps(receipt.data))
    (tool,) = await reader(saved).to_toolkit()
    assert set(tool.args) == {"include_output"}
    for status in ("running", "succeeded"):
        replies[f"GET /v1/runs/{RUN}"]["status"] = status
        value = await tool.ainvoke({"include_output": True})
        assert status in str(value)
        assert "units" not in str(value)
    assert [call.method for call in calls] == ["GET", "GET", "POST", "GET", "GET", "GET", "GET"]
    assert [call.url.path for call in calls[-4:]] == ["/v1/me", f"/v1/runs/{RUN}"] * 2


@pytest.mark.parametrize("status", ["running", "retry_wait", "cancel_requested", "failed", "timed_out", "cancelled"])
async def test_never_reveal_partial_output(service, status):
    replies, _ = service
    replies[f"GET /v1/runs/{RUN}"]["status"] = status
    result = await reader(allow_output=True, include_output=True).check_run()
    assert result.data["status"] == status
    assert "output" not in result.data
    assert result.data["has_inline_output"] is False


async def test_output_requires_both_choices_and_a_present_value(service):
    replies, _ = service
    assert "output" not in (await reader(allow_output=True).check_run()).data
    assert (await reader(allow_output=True, include_output=True).check_run()).data["output"] == {"units": 17}
    replies[f"GET /v1/runs/{RUN}"].pop("output")
    value = (await reader(allow_output=True, include_output=True).check_run()).data
    assert value == {"status": "succeeded", "pending": False, "has_inline_output": False}


@pytest.mark.parametrize(
    "changes",
    [
        {"approved": False},
        {"job_input": "[]"},
        {"job_input": '{"n":NaN}'},
        {"job_input": json.dumps({"value": "x" * 262144})},
        {"request_key": "invalid key"},
        {"job_name": "../inventory"},
    ],
)
async def test_reject_before_io(service, changes):
    _, calls = service
    with pytest.raises(PrimitiveError):
        await submitter(**changes).submit_job()
    assert not calls


@pytest.mark.parametrize("change", [{"scopes": ["read"]}, {"projectId": "other"}, {"environment": "production"}])
async def test_project_and_permission_checks(service, change):
    replies, calls = service
    replies["GET /v1/me"].update(change)
    with pytest.raises(PrimitiveError, match="project"):
        await submitter().submit_job()
    assert len(calls) == 1


async def test_stop_on_version_drift_or_a_replaced_receipt(service):
    replies, calls = service
    replies["GET /v1/jobs"]["items"][0]["activeVersionId"] = "other"
    with pytest.raises(PrimitiveError, match="version"):
        await submitter().submit_job()
    with pytest.raises(PrimitiveError, match="receipt"):
        await reader({**RECEIPT, "project_id": "other"}).check_run()
    replies[f"GET /v1/runs/{RUN}"]["id"] = "run_" + "f" * 32
    with pytest.raises(PrimitiveError, match="different run"):
        await reader().check_run()
    assert all(call.method == "GET" for call in calls)


@pytest.mark.parametrize(
    "reply",
    [
        httpx.ReadTimeout("upstream detail"),
        httpx.Response(307, headers={"Location": "https://other.invalid/"}),
        httpx.Response(429, text="upstream detail"),
        httpx.Response(202, text="upstream detail"),
        {"id": RUN, "job": "inventory", "versionId": "other", "status": "queued"},
    ],
)
async def test_uncertain_submission_never_retries_or_echoes_body(service, reply):
    replies, calls = service
    replies["POST /v1/jobs/inventory/runs"] = reply
    with pytest.raises(PrimitiveError, match="Check Runs") as error:
        await submitter().submit_job()
    assert "upstream detail" not in str(error.value)
    assert [call.method for call in calls] == ["GET", "GET", "POST"]
