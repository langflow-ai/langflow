"""A background run resumed after a Human Input pause keeps the run's tweaks.

Real flow (Chat Input -> Human Input -> one Chat Output per branch) through the
HTTP API: submit in background mode, wait for the pause, resume, then read the
stored messages. Nodes that run after the pause must see the same tweaks as
the nodes that ran before it.
"""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest
from langflow.services.database.models.flow.model import Flow
from langflow.services.database.models.jobs.model import JobStatus
from langflow.services.database.models.message.model import MessageTable
from lfx.services.deps import session_scope
from sqlmodel import select

from tests.unit.api.v2._hitl_flows import approval_flow_data, component_templates, wait_for_status

pytestmark = pytest.mark.usefixtures("client")


@pytest.fixture
async def approval_flow(client, created_api_key, logged_in_headers):
    """The approval flow from ``_hitl_flows``."""
    data = approval_flow_data(
        await component_templates(client, logged_in_headers, "ChatInput", "HumanInput", "ChatOutput")
    )
    flow_id = uuid4()
    async with session_scope() as session:
        session.add(Flow(id=flow_id, name="resume-tweaks-flow", data=data, user_id=created_api_key.user_id))
        await session.flush()
    yield str(flow_id)
    async with session_scope() as session:
        flow = await session.get(Flow, flow_id)
        if flow:
            await session.delete(flow)


async def test_resumed_run_applies_tweaks_to_nodes_after_the_pause(client, created_api_key, approval_flow):
    headers = {"x-api-key": created_api_key.api_key}
    submit = await client.post(
        "api/v2/workflows",
        json={
            "flow_id": approval_flow,
            "mode": "background",
            "tweaks": {
                "In": {"input_value": "hello", "sender_name": "TWEAKED-BEFORE"},
                "OutNo": {"sender_name": "TWEAKED-AFTER"},
            },
        },
        headers=headers,
    )
    assert submit.status_code == 200, submit.text
    job_id = submit.json()["job_id"]
    assert await wait_for_status(job_id, {JobStatus.SUSPENDED, JobStatus.FAILED}) == JobStatus.SUSPENDED

    resume = await client.post(
        f"api/v2/workflows/{job_id}/resume",
        json={"request_id": f"Ask:{job_id}", "decision": {"action_id": "reject"}},
        headers=headers,
    )
    assert resume.status_code == 200, resume.text
    assert await wait_for_status(job_id, {JobStatus.COMPLETED, JobStatus.FAILED}) == JobStatus.COMPLETED

    async with session_scope() as session:
        messages = (await session.exec(select(MessageTable).where(MessageTable.flow_id == UUID(approval_flow)))).all()
    sender_names = {(message.sender_name, message.text) for message in messages}
    assert ("TWEAKED-BEFORE", "hello") in sender_names
    assert ("TWEAKED-AFTER", "hello") in sender_names
