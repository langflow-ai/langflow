"""The MCP project and harness tools against the real app (ASGITransport), with no mocks."""

from uuid import uuid4

import pytest
from lfx.mcp import project_tools, server

from tests.unit.api.v1.test_mcp_client_server import mcp_client  # noqa: F401
from tests.unit.api.v1.test_project_config_write_through import agent_flow_data

pytestmark = pytest.mark.usefixtures("mcp_client")


async def agent_flow(client, headers, project_id: str) -> str:
    created = await client.post(
        "api/v1/flows/",
        json={"name": "Agent", "data": agent_flow_data(), "folder_id": project_id},
        headers=headers,
    )
    assert created.status_code == 201, created.text
    return created.json()["id"]


class TestProjects:
    async def test_types_publish_each_flow_contract(self):
        types = {project_type["name"]: project_type for project_type in await project_tools.list_project_types()}
        assert {"flows", "agent-harness", "tool-pack", "skill-pack"} <= set(types)
        contract = types["agent-harness"]["template"]["hooks"]["flow_contract"]
        assert contract["name"] == "Hook"
        assert contract["binding"]["validation_hint"]

    async def test_a_typed_project_is_created_and_read(self):
        created = await project_tools.create_project("Harness", "agent-harness", "An agent")
        assert created["project_type"] == "agent-harness"
        assert await project_tools.get_project(created["id"]) == {**created, "project_config": None, "flows": []}

    async def test_a_starter_brings_its_flows(self):
        created = await project_tools.create_project_from_starter("research")
        project = await project_tools.get_project(created["id"])
        assert project["project_type"] == "agent-harness"
        assert project["flows"]
        assert all(set(flow) == {"id", "name", "description"} for flow in project["flows"])

    async def test_a_change_keeps_the_keys_it_leaves_out(self, client, logged_in_headers):
        project = (await project_tools.create_project("Kept", "agent-harness"))["id"]
        agent = await agent_flow(client, logged_in_headers, project)

        saved = await project_tools.update_project_config(project, {"agent_flow_id": agent, "system_prompt": "Terse"})
        assert set(saved) == {"flows_updated", "fields_skipped", "flows_locked", "restore_version_ids"}
        assert saved["flows_updated"] == 1
        assert agent in saved["restore_version_ids"]
        await project_tools.update_project_config(project, {"n_messages": 5})
        config = (await project_tools.get_project(project))["project_config"]
        assert (config["agent_flow_id"], config["system_prompt"], config["n_messages"]) == (agent, "Terse", 5)

        await project_tools.update_project_config(project, {"n_messages": None})
        assert "n_messages" not in (await project_tools.get_project(project))["project_config"]

    async def test_a_refusal_passes_the_servers_reason_through(self, client, logged_in_headers):
        project = (await project_tools.create_project("Refused", "agent-harness"))["id"]
        agent = await agent_flow(client, logged_in_headers, project)
        hook = {
            "flow_id": agent,
            "node_id": "n",
            "output_name": "o",
            "revision": "r",
            "on_event": "before_tool_call",
            "mode": "control",
        }
        with pytest.raises(RuntimeError, match=r"\(422\): Invalid flow bindings.*flow_bindings\.hooks\.0: Controlling"):
            await project_tools.update_project_config(
                project, {"agent_flow_id": agent, "flow_bindings": {"hooks": [hook]}}
            )
        with pytest.raises(RuntimeError, match=r"\(404\): Project not found"):
            await project_tools.get_project(str(uuid4()))

    async def test_batch_drives_the_project_tools(self):
        created, read = await server.batch(
            [
                {"tool": "create_project", "args": {"name": "Batched", "project_type": "tool-pack"}},
                {"tool": "get_project", "args": {"project_id": "$0.id"}},
            ]
        )
        assert read["id"] == created["id"]
        assert read["project_type"] == "tool-pack"
