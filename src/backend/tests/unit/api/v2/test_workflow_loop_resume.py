"""A loop vertex that asked for a decision runs again on resume through the v2 Workflows API.

Chat Input -> Asks Loop <-> Body, and Asks Loop's Done -> Chat Output. Asks Loop stops its own body, which marks it
inactive, and pauses. The build path's resume un-builds it and must make it active again, or it never runs.
"""

from uuid import UUID, uuid4

import pytest
from langflow.services.database.models.flow.model import Flow
from langflow.services.deps import get_job_service
from lfx.components.input_output import ChatInput, ChatOutput
from lfx.graph import Graph
from lfx.services.deps import session_scope

from tests.unit.api.v1.conftest import allow_edited_component_code  # noqa: F401
from tests.unit.api.v2._asks_loop import AsksLoop, Body
from tests.unit.api.v2.test_workflow_skills import wait_status


def asks_loop_flow() -> dict:
    chat_input = ChatInput(_id="ChatInput-in001")
    loop = AsksLoop(_id="AsksLoop-al001")
    loop.set(state=chat_input.message_response)
    body = Body(_id="Body-bd001")
    body.set(item=loop.loop_output)
    loop.set(loop=body.work)
    chat_output = ChatOutput(_id="ChatOutput-out01")
    chat_output.set(input_value=loop.done_output)
    return Graph(chat_input, chat_output).dump()["data"]


@pytest.mark.usefixtures("allow_edited_component_code")
async def test_a_loop_vertex_that_paused_runs_again_on_resume(client, created_api_key, active_user):
    flow_id = uuid4()
    async with session_scope() as session:
        session.add(Flow(id=flow_id, name=f"asks-loop-{flow_id}", data=asks_loop_flow(), user_id=active_user.id))
    headers = {"x-api-key": created_api_key.api_key}
    started = await client.post(
        "/api/v2/workflows",
        headers=headers,
        json={"flow_id": str(flow_id), "input_value": "hello", "mode": "background"},
    )
    assert started.status_code == 200, started.text
    job_id = started.json()["job_id"]
    await wait_status(client, headers, job_id, {"suspended"})
    card = await get_job_service().get_pending_human_request(UUID(job_id))
    assert card["request_id"].startswith("AsksLoop-al001:")

    resumed = await client.post(
        f"/api/v2/workflows/{job_id}/resume",
        headers=headers,
        json={"request_id": card["request_id"], "decision": {"action_id": "approve"}},
    )
    assert resumed.status_code == 200, resumed.text
    done = await wait_status(client, headers, job_id, {"completed"})

    assert done["output"]["text"] == "hello: approve"
