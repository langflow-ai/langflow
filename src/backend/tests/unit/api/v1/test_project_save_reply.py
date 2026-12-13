from copy import deepcopy
from uuid import UUID

import pytest
from langflow.services.authorization import fetch, guards
from langflow.services.database.models.flow.model import Flow
from langflow.services.database.models.flow.utils import graph_change
from langflow.services.database.models.folder.config_writer import config_from_request, write_project_config_to_flows
from langflow.services.database.models.folder.model import Folder
from langflow.services.database.models.user.model import User
from langflow.services.deps import get_settings_service, session_scope

from tests.unit.api.v1.test_project_config_write_through import (
    agent_flow_data,
    create_flow,
    create_project,
    echo_flow_data,
    plain_flow_data,
    save_config,
    stored_flow,
    stored_template,
)
from tests.unit.api.v1.test_project_context_bindings import setup_context
from tests.unit.api.v1.test_project_hook_bindings import setup_hooks
from tests.unit.api.v1.test_project_instruction_bindings import setup_binding

N_MESSAGES = ["data", "node", "template", "n_messages", "value"]


def apply_change(graph: dict, change: dict) -> dict:
    nodes = {n["id"]: deepcopy(n) for n in graph["nodes"] if n["id"] not in change["nodes_removed"]}
    for node_id, ops in change["node_values"].items():
        for op in ops:
            *parents, leaf = op["path"]
            target = nodes[node_id]
            for key in parents:
                target = target.setdefault(key, {})
            if op["op"] == "set":
                target[leaf] = deepcopy(op["value"])
            else:
                del target[leaf]
    nodes.update({n["id"]: n for n in change["nodes_added"] if n["id"] not in nodes})
    edges = {e["id"]: e for e in graph["edges"] if e["id"] not in change["edges_removed"]}
    edges.update({e["id"]: e for e in change["edges_added"] if e["id"] not in edges})
    return {**graph, "nodes": nodes, "edges": edges}


def by_id(graph: dict) -> dict:
    return {**graph, "nodes": {n["id"]: n for n in graph["nodes"]}, "edges": {e["id"]: e for e in graph["edges"]}}


async def api_flow(client, headers, project, name="Agent") -> str:
    response = await client.post(
        "api/v1/flows/", json={"name": name, "data": agent_flow_data(), "folder_id": project}, headers=headers
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def value_kind(client, headers, user):
    project = await create_project(client, headers, name="Reply value")
    agent = await create_flow(user, folder_id=project, data=agent_flow_data(), name="Agent")
    return project, agent, [{"n_messages": 7}]


async def tool_added_kind(client, headers, user):
    project = await create_project(client, headers, name="Reply tool")
    agent = await create_flow(user, folder_id=project, data=agent_flow_data(), name="Agent")
    tool = await create_flow(user, folder_id=project, data=echo_flow_data(), name="echo")
    return project, agent, [{"agent_flow_id": agent, "tools": [tool]}]


async def tool_removed_kind(client, headers, user):
    project, agent, [config] = await tool_added_kind(client, headers, user)
    return project, agent, [config, {**config, "tools": []}]


async def tool_pack_kind(client, headers, user):
    pack = await create_project(client, headers, name="Reply tools", project_type="tool-pack")
    source = await create_flow(user, folder_id=pack, name="Reusable lookup", data=echo_flow_data())
    await save_config(client, headers, pack, {"tools": [source]})
    manifest = (await client.get(f"/api/v1/projects/{pack}/tool-pack", headers=headers)).json()
    project = await create_project(client, headers, name="Reply pack consumer")
    agent = await create_flow(user, folder_id=project, name="Agent", data=agent_flow_data())
    return project, agent, [{"agent_flow_id": agent, "tools": [], "tool_packs": [manifest["reference"]]}]


async def hook_kind(client, headers, user):
    project, agent, _, config = await setup_hooks(client, headers, user)
    return project, agent, [config]


async def hook_unbound_kind(client, headers, user):
    project, agent, [config] = await hook_kind(client, headers, user)
    return project, agent, [config, {**config, "flow_bindings": {}}]


async def instructions_kind(client, headers, user):
    project, agent, _, config = await setup_binding(client, headers, user)
    return project, agent, [config]


async def skills_kind(client, headers, user):
    pack = await create_project(client, headers, name="Reply skills", project_type="skill-pack")
    skill = {"name": "research", "description": "Research a question", "instructions": "Use original sources."}
    await save_config(client, headers, pack, {"skills": [skill]})
    manifest = (await client.get(f"/api/v1/projects/{pack}/skill-pack", headers=headers)).json()
    project = await create_project(client, headers, name="Reply skill consumer")
    agent = await create_flow(user, folder_id=project, name="Agent", data=agent_flow_data())
    return project, agent, [{"agent_flow_id": agent, "skill_packs": [manifest["reference"]]}]


async def slot_kind(client, headers, user):
    project, agent, _, config = await setup_context(client, headers, user)
    return project, agent, [config]


KINDS = {
    "value": value_kind,
    "tool_added": tool_added_kind,
    "tool_removed": tool_removed_kind,
    "tool_pack_added": tool_pack_kind,
    "hook_bound": hook_kind,
    "hook_unbound": hook_unbound_kind,
    "instructions_bound": instructions_kind,
    "skills_bound": skills_kind,
    "slot_bound": slot_kind,
}


@pytest.mark.parametrize("initial", [None, {"n_messages": 20, "system_prompt": "Original"}])
async def test_a_config_save_cannot_replace_a_newer_project_snapshot(client, logged_in_headers, active_user, initial):
    project = await create_project(client, logged_in_headers, name="Project snapshot")
    agent = await create_flow(active_user, folder_id=project, data=agent_flow_data(), name="Agent")
    url = f"/api/v1/projects/{project}"
    if initial is not None:
        await save_config(client, logged_in_headers, project, initial)

    async def read_config():
        response = await client.get(url, params={"page": 1, "size": 1}, headers=logged_in_headers)
        assert response.status_code == 200, response.text
        return response.json()["folder"]["project_config"]

    async def apply(snapshot):
        return await client.patch(
            url,
            json={"expected_project_config": snapshot, "project_config": {**(snapshot or {}), "n_messages": 7}},
            headers=logged_in_headers,
        )

    before = await read_config()
    await save_config(client, logged_in_headers, project, {**(initial or {}), "system_prompt": "Colleague"})
    latest = await read_config()
    version = (await stored_flow(agent)).version_token

    refused = await apply(before)
    assert refused.status_code == 409, refused.text
    assert await read_config() == latest
    assert (await stored_flow(agent)).version_token == version

    accepted = await apply(latest)
    assert accepted.status_code == 200, accepted.text
    assert (await read_config())["system_prompt"] == "Colleague"
    assert (await stored_template(agent))["n_messages"]["value"] == 7


async def test_the_reply_names_the_version_it_replaced_and_the_value_it_set(client, logged_in_headers, active_user):
    project = await create_project(client, logged_in_headers, name="Reply basics")
    agent = await api_flow(client, logged_in_headers, project)
    before = await stored_flow(agent)
    read_before = await client.get(f"api/v1/flows/{agent}", headers=logged_in_headers)

    saved = await save_config(client, logged_in_headers, project, {"n_messages": 7})

    after = await stored_flow(agent)
    assert list(saved["flow_rewrites"]) == [agent]
    rewrite = saved["flow_rewrites"][agent]
    built_on = rewrite["built_on"]
    assert built_on["version_token"] == str(before.version_token)
    assert built_on["last_modified_by"] == str(active_user.id)
    assert built_on["last_modified_by_username"] == active_user.username
    assert rewrite["version_token"] == str(after.version_token) != built_on["version_token"]
    assert built_on["updated_at"] == read_before.json()["updated_at"]
    read = await client.get(f"api/v1/flows/{agent}", headers=logged_in_headers)
    assert rewrite["updated_at"] == read.json()["updated_at"]
    assert rewrite["change"] == {
        "nodes_added": [],
        "nodes_removed": [],
        "node_values": {"Agent-1": [{"op": "set", "path": N_MESSAGES, "value": 7}]},
        "edges_added": [],
        "edges_removed": [],
    }


@pytest.mark.parametrize("setup", KINDS.values(), ids=list(KINDS))
async def test_the_reply_states_the_whole_change(client, logged_in_headers, active_user, setup):
    project, agent, configs = await setup(client, logged_in_headers, active_user)
    for config in configs[:-1]:
        await save_config(client, logged_in_headers, project, config)
    before = (await stored_flow(agent)).data

    saved = await save_config(client, logged_in_headers, project, configs[-1])

    assert saved["flows_updated"] == 1
    assert list(saved["flow_rewrites"]) == [agent]
    merged = apply_change(before, saved["flow_rewrites"][agent]["change"])
    assert merged == by_id((await stored_flow(agent)).data)


def test_a_changed_edge_is_stated_as_removed_and_added():
    edge = {"id": "e1", "source": "A", "target": "B", "data": {"targetHandle": {"fieldName": "input_value"}}}
    before = {"nodes": [{"id": "A"}, {"id": "B"}], "edges": [edge]}
    after = deepcopy(before)
    after["edges"][0]["data"]["targetHandle"]["fieldName"] = "system_prompt"

    change = graph_change(before, after).model_dump(mode="json")

    assert apply_change(before, change) == by_id(after)


def test_an_edge_without_an_id_is_left_out_of_the_change():
    nodes = [{"id": "A"}, {"id": "B"}]
    before = {"nodes": nodes, "edges": [{"source": "A", "target": "B", "data": {}}]}
    after = {
        "nodes": nodes,
        "edges": [{"source": "B", "target": "A", "data": {}}, {"id": "e1", "source": "A", "target": "B", "data": {}}],
    }

    assert graph_change(before, after).model_dump(mode="json") == {
        "nodes_added": [],
        "nodes_removed": [],
        "node_values": {},
        "edges_added": [{"id": "e1", "source": "A", "target": "B", "data": {}}],
        "edges_removed": [],
    }


async def test_creating_a_project_replies_with_the_flows_it_wrote(client, logged_in_headers):
    elsewhere = await create_project(client, logged_in_headers, name="Reply create source")
    agent = await api_flow(client, logged_in_headers, elsewhere)
    before = await stored_flow(agent)

    response = await client.post(
        "api/v1/projects/",
        json={
            "name": "Reply created",
            "project_type": "agent-harness",
            "project_config": {"n_messages": 7},
            "flows_list": [agent],
        },
        headers=logged_in_headers,
    )

    assert response.status_code == 201, response.text
    rewrite = response.json()["flow_rewrites"][agent]
    assert rewrite["built_on"]["version_token"] == str(before.version_token)
    assert rewrite["version_token"] == str((await stored_flow(agent)).version_token)
    assert rewrite["change"]["node_values"] == {"Agent-1": [{"op": "set", "path": N_MESSAGES, "value": 7}]}


async def test_a_save_between_project_saves_is_what_the_next_save_built_on(client, logged_in_headers, user_two):
    project = await create_project(client, logged_in_headers, name="Reply built on")
    agent = await api_flow(client, logged_in_headers, project)
    first = await save_config(client, logged_in_headers, project, {"n_messages": 7})
    data = (await stored_flow(agent)).data
    data["nodes"][0]["position"] = {"x": 10, "y": 20}
    patched = await client.patch(
        f"api/v1/flows/{agent}",
        json={"data": data},
        headers={**logged_in_headers, "If-Match": first["flow_rewrites"][agent]["version_token"]},
    )
    assert patched.status_code == 200, patched.text

    second = await save_config(client, logged_in_headers, project, {"n_messages": 8})

    assert second["flow_rewrites"][agent]["built_on"]["version_token"] == patched.json()["version_token"]
    async with session_scope() as session:
        row = await session.get(Flow, UUID(agent))
        row.last_modified_by = user_two.id
        session.add(row)

    third = await save_config(client, logged_in_headers, project, {"n_messages": 9})

    built_on = third["flow_rewrites"][agent]["built_on"]
    assert built_on["version_token"] == second["flow_rewrites"][agent]["version_token"]
    assert built_on["last_modified_by"] == str(user_two.id)
    assert built_on["last_modified_by_username"] == user_two.username


async def test_only_a_flow_the_save_writes_gets_an_entry(client, logged_in_headers, active_user):
    project = await create_project(client, logged_in_headers, name="Reply entries")
    agent = await create_flow(active_user, folder_id=project, data=agent_flow_data(), name="Agent")
    await save_config(client, logged_in_headers, project, {"n_messages": 7})

    unchanged = await save_config(client, logged_in_headers, project, {"n_messages": 7})

    assert unchanged["flows_updated"] == 0
    assert unchanged["flow_rewrites"] == {}
    async with session_scope() as session:
        row = await session.get(Flow, UUID(agent))
        row.locked = True
        session.add(row)

    locked = await save_config(client, logged_in_headers, project, {"n_messages": 8})

    assert locked["flows_locked"] == 1
    assert locked["flow_rewrites"] == {}
    async with session_scope() as session:
        row = await session.get(Flow, UUID(agent))
        row.locked = False
        session.add(row)
    async with session_scope() as session:
        folder = await session.get(Folder, UUID(project))
        previous = folder.project_config
        folder.project_config = config_from_request({"n_messages": 9}, previous)
        user = await session.get(User, active_user.id)
        checked = await write_project_config_to_flows(
            session, folder, current_user=user, previous_config=previous, check_only=True
        )
        await session.rollback()
    assert checked.flow_rewrites == {}
    assert (await stored_template(agent))["n_messages"]["value"] == 7


async def test_an_edge_stored_without_an_id_saves(client, logged_in_headers, active_user):
    project = await create_project(client, logged_in_headers, name="Reply id-less edge")
    data = agent_flow_data()
    data["nodes"] += plain_flow_data()["nodes"]
    edge = {"source": "ChatInput-1", "target": "Agent-1", "data": {}}
    data["edges"].append(edge)
    agent = await create_flow(active_user, folder_id=project, data=data, name="Agent")

    saved = await save_config(client, logged_in_headers, project, {"n_messages": 7})

    assert saved["flow_rewrites"][agent]["change"] == {
        "nodes_added": [],
        "nodes_removed": [],
        "node_values": {"Agent-1": [{"op": "set", "path": N_MESSAGES, "value": 7}]},
        "edges_added": [],
        "edges_removed": [],
    }
    assert (await stored_flow(agent)).data["edges"] == [edge]


async def test_a_tool_added_next_to_an_edge_stored_without_an_id_states_its_connection(
    client, logged_in_headers, active_user
):
    project = await create_project(client, logged_in_headers, name="Reply id-less edge and tool")
    data = agent_flow_data()
    data["nodes"] += plain_flow_data()["nodes"]
    data["edges"].append({"source": "ChatInput-1", "target": "Agent-1", "data": {}})
    agent = await create_flow(active_user, folder_id=project, data=data, name="Agent")
    tool = await create_flow(active_user, folder_id=project, data=echo_flow_data(), name="echo")

    saved = await save_config(client, logged_in_headers, project, {"agent_flow_id": agent, "tools": [tool]})

    change = saved["flow_rewrites"][agent]["change"]
    [added] = change["nodes_added"]
    stored = (await stored_flow(agent)).data
    tool_edges = [edge for edge in stored["edges"] if edge.get("source") == added["id"]]
    assert tool_edges
    assert change["edges_added"] == tool_edges


class _CrossUserAuthorization:
    async def supports_cross_user_fetch(self) -> bool:
        return True

    async def is_enabled(self) -> bool:
        return True

    async def enforce(self, **_kwargs) -> bool:
        return True

    async def batch_enforce(self, **kwargs) -> list[bool]:
        return [True] * len(kwargs.get("requests", []))


async def test_a_caller_who_does_not_own_the_flow_gets_its_change_without_secrets(
    client, logged_in_headers, active_user, user_two_api_key, monkeypatch
):
    editor_headers = {"x-api-key": user_two_api_key}
    plugin = _CrossUserAuthorization()
    monkeypatch.setattr(get_settings_service().auth_settings, "AUTHZ_ENABLED", True)
    monkeypatch.setattr(fetch, "get_authorization_service", lambda: plugin)
    monkeypatch.setattr(guards, "get_authorization_service", lambda: plugin)
    project = await create_project(client, logged_in_headers, name="Reply secrets")
    data = agent_flow_data()
    data["nodes"][0]["data"]["node"]["template"]["system_prompt"].update(password=True, value="")
    agent = await create_flow(active_user, folder_id=project, data=data, name="Agent")
    path = ["data", "node", "template", "system_prompt", "value"]

    client.cookies.clear()
    editor = await save_config(client, editor_headers, project, {"system_prompt": "sk-editor"})
    owner = await save_config(client, logged_in_headers, project, {"system_prompt": "sk-owner"})

    assert editor["flow_rewrites"][agent]["change"]["node_values"] == {
        "Agent-1": [{"op": "set", "path": path, "value": None}]
    }
    assert owner["flow_rewrites"][agent]["change"]["node_values"] == {
        "Agent-1": [{"op": "set", "path": path, "value": "sk-owner"}]
    }
    assert (await stored_template(agent))["system_prompt"]["value"] == "sk-owner"
