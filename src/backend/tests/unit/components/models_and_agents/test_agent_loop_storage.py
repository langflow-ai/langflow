"""A bound loop flow runs quiet: its own chat messages stay out of the store, its transaction rows do not.

The Agent stores its answer, so the loop flow's Chat Output on Last Message would store it a second time. Real message
store, real transaction log, real graphs, a scripted model.
"""

from uuid import UUID, uuid4

from langflow.memory import aget_messages
from langflow.services.database.models.transactions.crud import get_transactions_by_flow_id
from langflow.services.deps import session_scope
from lfx.projects.bindings import FlowBinding, flow_revision

from tests.unit.api.v1.test_project_config_write_through import create_flow
from tests.unit.api.v2.test_workflow_agent_loop import loop_flow_data
from tests.unit.components.models_and_agents.test_agent_loop_tool_scope import (
    ReadsHistory,
    agent_graph,
    stored_agent_flow,
)


async def test_the_loop_flow_stores_no_chat_message_and_logs_its_transactions(client, active_user):  # noqa: ARG001
    loop = loop_flow_data()
    loop_id = await create_flow(active_user, folder_id=None, data=loop, name="Loop")
    binding = FlowBinding(
        flow_id=loop_id, node_id="WhileLoop-wl001", output_name="last_message", revision=flow_revision(loop)
    )
    agent_flow_id = await stored_agent_flow(active_user, binding)
    session_id = f"loop-storage-{uuid4()}"
    graph = agent_graph(ReadsHistory(), flow_id=agent_flow_id, user_id=str(active_user.id), loop_binding=binding)
    graph.session_id = session_id

    async for _ in graph.async_start():
        pass

    def stored(flow_id):
        return aget_messages(session_id=session_id, flow_id=UUID(flow_id), user_id=active_user.id, order="ASC")

    shown = [(m.sender, m.text) for m in await stored(agent_flow_id)]
    assert shown == [("User", "What did I say?"), ("Machine", "done")]
    assert await stored(loop_id) == []
    async with session_scope() as db:
        transactions = await get_transactions_by_flow_id(db, UUID(loop_id))
    assert {"WhileLoop-wl001", "ChatOutput-co001"} <= {t.vertex_id for t in transactions}
