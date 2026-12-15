"""The MCP project and harness tools against the real app (ASGITransport), with no mocks."""

import json
import re
from uuid import uuid4

import pytest
from langflow.api.v1 import agentic_mcp
from langflow.services.deps import get_storage_service
from lfx.mcp import project_tools, server
from lfx.projects.artifacts import ArtifactExecution, SourcedReport, SourceRecord, store_report
from mcp.server.fastmcp.exceptions import ToolError

from tests.unit.api.v1.test_mcp_client_server import mcp_client  # noqa: F401
from tests.unit.api.v1.test_project_config_write_through import agent_flow_data, echo_flow_data

pytestmark = pytest.mark.usefixtures("mcp_client")


async def agent_flow(client, headers, project_id: str, data: dict | None = None, name: str = "Agent") -> str:
    created = await client.post(
        "api/v1/flows/",
        json={"name": name, "data": data or agent_flow_data(), "folder_id": project_id},
        headers=headers,
    )
    assert created.status_code == 201, created.text
    return created.json()["id"]


def change_prompt_before_next_save(client, project: str) -> None:
    async def change_prompt(request):
        if request.method == "PATCH" and request.url.path == f"/api/v1/projects/{project}":
            client.event_hooks["request"].remove(change_prompt)
            await project_tools.update_project_config(project, {"system_prompt": "Colleague"})

    client.event_hooks["request"].append(change_prompt)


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

    async def test_a_first_save_cannot_overwrite_a_concurrent_edit(self, client):
        project = (await project_tools.create_project("First save", "agent-harness"))["id"]
        change_prompt_before_next_save(client, project)

        with pytest.raises(RuntimeError, match=r"\(409\): The project changed during save"):
            await project_tools.update_project_config(project, {"n_messages": 7})

        config = (await project_tools.get_project(project))["project_config"]
        assert config["system_prompt"] == "Colleague"
        assert "n_messages" not in config
        await project_tools.update_project_config(project, {"n_messages": 7})
        config = (await project_tools.get_project(project))["project_config"]
        assert (config["system_prompt"], config["n_messages"]) == ("Colleague", 7)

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


HOOK = {"on_event": "before_tool_call", "mode": "control", "on_failure": "stop"}
PERMISSIONS_SPEC = """name: Permissions
nodes:
  R: PermissionRequest
  G: PermissionGate
edges:
  R.request -> G.request
config:
  G.action: approve
"""
HOOK_SPEC = """name: Hook
nodes:
  E: HookEvent
  H: Hook
edges:
  E.event -> H.event
"""


async def harness(client, headers) -> tuple[str, str]:
    project = (await project_tools.create_project("Slots", "agent-harness"))["id"]
    agent = await agent_flow(client, headers, project)
    await project_tools.update_project_config(project, {"agent_flow_id": agent})
    return project, agent


async def flow_bindings(project: str) -> dict:
    return (await project_tools.get_project(project))["project_config"].get("flow_bindings", {})


async def bind(project: str, field_name: str, flow_id: str, **item) -> dict:
    return await project_tools.bind_slots(project, [{"field_name": field_name, "flow_id": flow_id, **item}])


async def two_terminal_hook(client, headers, project: str) -> tuple[str, str, str]:
    """A Hook flow with two Hook components on one event, both with the output ``decision``."""
    hook = (await project_tools.create_slot_flow(project, "hooks"))["id"]
    flow = (await client.get(f"api/v1/flows/{hook}", headers=headers)).json()
    event = next(node["id"] for node in flow["data"]["nodes"] if node["data"]["type"] == "HookEvent")
    first = next(node["id"] for node in flow["data"]["nodes"] if node["data"]["type"] == "Hook")
    second = (await server.add_component(hook, "Hook"))["id"]
    await server.connect_components(hook, event, "event", second, "event")
    return hook, first, second


class TestSlots:
    async def test_binding_cannot_overwrite_a_concurrent_edit(self, client, logged_in_headers):
        project, _ = await harness(client, logged_in_headers)
        hook = (await project_tools.create_slot_flow(project, "hooks"))["id"]
        change_prompt_before_next_save(client, project)

        with pytest.raises(RuntimeError, match=r"\(409\): The project changed during save"):
            await bind(project, "hooks", hook, options=HOOK)

        config = (await project_tools.get_project(project))["project_config"]
        assert config["system_prompt"] == "Colleague"
        assert not config.get("flow_bindings")

        await bind(project, "hooks", hook, options=HOOK)
        config = (await project_tools.get_project(project))["project_config"]
        assert config["system_prompt"] == "Colleague"
        (bound,) = config["flow_bindings"]["hooks"]
        assert bound["flow_id"] == hook

    async def test_each_flow_field_gets_a_flow_that_meets_its_contract(self):
        project = (await project_tools.create_project("Contracts", "agent-harness"))["id"]
        types = {project_type["name"]: project_type for project_type in await project_tools.list_project_types()}
        fields = [
            name for name, field in types["agent-harness"]["template"].items() if field.get("supports_flow_binding")
        ]
        assert set(fields) == {
            "system_prompt",
            "hooks",
            "context_strategy",
            "compaction",
            "tool_policy",
            "agentic_loop",
        }
        for field_name in fields:
            created = await project_tools.create_slot_flow(project, field_name)
            assert created["project_id"] == project
            checked = await project_tools.check_slot_flow(project, field_name, created["id"])
            assert checked["valid"], (field_name, checked)
            rows = await project_tools.list_binding_candidates(project, field_name)
            assert created["id"] in {row["flow_id"] for row in rows}, field_name

    async def test_binding_is_idempotent_and_an_edit_needs_a_new_binding(self, client, logged_in_headers):
        project, _ = await harness(client, logged_in_headers)
        hook = (await project_tools.create_slot_flow(project, "hooks"))["id"]

        await bind(project, "hooks", hook, options=HOOK)
        await bind(project, "hooks", hook, options=HOOK)
        await bind(project, "hooks", hook)
        (bound,) = (await flow_bindings(project))["hooks"]
        (row,) = await project_tools.list_binding_candidates(project, "hooks")
        assert (bound["flow_id"], bound["revision"]) == (hook, row["revision"])
        assert {key: bound[key] for key in HOOK} == HOOK

        after = {"on_event": "after_tool_call", "mode": "observe", "on_failure": "continue"}
        await bind(project, "hooks", hook, options=after)
        flow = (await client.get(f"api/v1/flows/{hook}", headers=logged_in_headers)).json()
        node = next(node["id"] for node in flow["data"]["nodes"] if node["data"]["type"] == "Hook")
        await server.configure_component(hook, node, {"reason": "Edited after review"})
        with pytest.raises(RuntimeError, match=r"\(422\): .*The Hook flow changed"):
            await project_tools.update_project_config(project, {"n_messages": 3})

        saved = await bind(project, "hooks", hook)
        assert set(saved) == {"flows_updated", "fields_skipped", "flows_locked", "restore_version_ids"}
        (row,) = await project_tools.list_binding_candidates(project, "hooks")
        rebound = (await flow_bindings(project))["hooks"]
        assert row["revision"] != bound["revision"]
        assert [entry["revision"] for entry in rebound] == [row["revision"]] * 2
        assert [{key: entry[key] for key in HOOK} for entry in rebound] == [HOOK, after]
        await project_tools.update_project_config(project, {"n_messages": 3})

    async def test_two_terminals_that_share_an_output_name_are_chosen_by_node_id(self, client, logged_in_headers):
        project, _ = await harness(client, logged_in_headers)
        hook, _, second = await two_terminal_hook(client, logged_in_headers, project)
        other = (await project_tools.create_slot_flow(project, "hooks"))["id"]

        with pytest.raises(ValueError, match=rf"2 outputs .*node_id.*'node_id': '{re.escape(second)}'") as ambiguous:
            await bind(project, "hooks", hook, options=HOOK)
        assert other not in str(ambiguous.value)
        await bind(project, "hooks", hook, node_id=second, options=HOOK)
        (bound,) = (await flow_bindings(project))["hooks"]
        assert (bound["node_id"], bound["output_name"]) == (second, "decision")

    async def test_a_second_live_terminal_with_the_same_output_name_gets_its_own_hook(self, client, logged_in_headers):
        project, _ = await harness(client, logged_in_headers)
        hook, first, second = await two_terminal_hook(client, logged_in_headers, project)
        await bind(project, "hooks", hook, node_id=first, options=HOOK)
        with pytest.raises(ValueError, match=r"Cannot bind hooks\. Pass its settings in options"):
            await bind(project, "hooks", hook, node_id=second)

        observe = {"on_event": "before_tool_call", "mode": "observe", "on_failure": "continue"}
        await bind(project, "hooks", hook, node_id=second, options=observe)
        hooks = (await flow_bindings(project))["hooks"]
        assert [(entry["node_id"], entry["mode"]) for entry in hooks] == [(first, "control"), (second, "observe")]
        await project_tools.update_project_config(project, {"n_messages": 3})

    async def test_what_cannot_be_bound_is_refused_before_saving(self, client, logged_in_headers):
        project, agent = await harness(client, logged_in_headers)
        hook = (await project_tools.create_slot_flow(project, "hooks"))["id"]
        with pytest.raises(ValueError, match=r"0 outputs .* check_slot_flow"):
            await bind(project, "hooks", agent)
        with pytest.raises(
            ValueError, match=r"Cannot bind hooks\. Pass its settings in options: on_event.*Field required"
        ):
            await bind(project, "hooks", hook)
        unknown = {"field_name": "hooks", "flow_id": hook, "on_event": "before_tool_call"}
        with pytest.raises(
            ValueError, match=r"takes field_name and flow_id.*\(bindings\.0\.on_event: Extra inputs are not permitted\)"
        ):
            await project_tools.bind_slots(project, [unknown])
        with pytest.raises(ValueError, match=r"\(bindings\.0\.field_name: Field required\)"):
            await project_tools.bind_slots(project, [{"flow_id": hook}])
        # Over MCP the item schema refuses the key before the tool runs.
        misplaced = {"field_name": "tool_policy", "flow_id": hook, "timeout_seconds": 42}
        with pytest.raises(ToolError, match=r"timeout_seconds\n  Extra inputs are not permitted"):
            await server.mcp.call_tool("bind_slots", {"project_id": project, "bindings": [misplaced]})
        assert await flow_bindings(project) == {}

    async def test_a_rebind_follows_flows_rebuilt_from_a_spec(self, client, logged_in_headers):
        project, _ = await harness(client, logged_in_headers)
        policy = (await project_tools.create_slot_flow(project, "tool_policy"))["id"]
        hook = (await project_tools.create_slot_flow(project, "hooks"))["id"]
        await bind(project, "tool_policy", policy, options={"timeout_seconds": 42})
        await bind(project, "hooks", hook, options=HOOK)
        before = await flow_bindings(project)

        await server.update_flow_from_spec(policy, PERMISSIONS_SPEC)
        await server.update_flow_from_spec(hook, HOOK_SPEC)
        with pytest.raises(RuntimeError, match=r"\(422\): Could not bind Hooks: The selected Hook output is missing"):
            await project_tools.update_project_config(project, {"n_messages": 3})

        with pytest.raises(RuntimeError, match=r"\(422\): Could not bind Hooks"):
            await bind(project, "tool_policy", policy)
        await project_tools.bind_slots(
            project,
            [{"field_name": "tool_policy", "flow_id": policy}, {"field_name": "hooks", "flow_id": hook, "options": {}}],
        )
        after = await flow_bindings(project)
        assert after["tool_policy"]["node_id"] != before["tool_policy"]["node_id"]
        assert after["tool_policy"]["timeout_seconds"] == 42
        (rebound,) = after["hooks"]
        assert rebound["node_id"] != before["hooks"][0]["node_id"]
        assert {key: rebound[key] for key in HOOK} == HOOK
        await project_tools.update_project_config(project, {"n_messages": 3})

    async def test_a_hook_rebound_with_options_after_a_spec_edit_replaces_its_old_binding(
        self, client, logged_in_headers
    ):
        project, _ = await harness(client, logged_in_headers)
        hook = (await project_tools.create_slot_flow(project, "hooks"))["id"]
        await bind(project, "hooks", hook, options=HOOK)
        await server.update_flow_from_spec(hook, HOOK_SPEC)

        observe = {"on_event": "before_tool_call", "mode": "observe", "on_failure": "continue"}
        await bind(project, "hooks", hook, options=observe)
        (rebound,) = (await flow_bindings(project))["hooks"]
        assert {key: rebound[key] for key in observe} == observe
        await project_tools.update_project_config(project, {"n_messages": 3})

    async def test_configure_component_cannot_write_a_binding_by_hand(self, client, logged_in_headers):
        _, agent = await harness(client, logged_in_headers)
        flow = (await client.get(f"api/v1/flows/{agent}", headers=logged_in_headers)).json()
        node = flow["data"]["nodes"][0]["id"]
        with pytest.raises(ValueError, match=r"'context_binding'.*bind_slots"):
            await server.configure_component(agent, node, {"context_binding": "{}"})
        after = (await client.get(f"api/v1/flows/{agent}", headers=logged_in_headers)).json()
        assert after["data"] == flow["data"]


class TestPacksReportsAndCandidates:
    async def test_packs_attach_by_reference_and_the_candidate_is_written_once(
        self, client, logged_in_headers, tmp_path
    ):
        tools = (await project_tools.create_project("Tools", "tool-pack"))["id"]
        source = await agent_flow(client, logged_in_headers, tools, echo_flow_data(), name="Lookup")
        await project_tools.update_project_config(tools, {"tools": [source]})
        tool_pack = await project_tools.get_tool_pack(tools)
        assert [tool["name"] for tool in tool_pack["tools"]] == ["Lookup"]
        skills = (await project_tools.create_project("Skills", "skill-pack"))["id"]
        skill = {
            "name": "research",
            "description": "Research a question",
            "instructions": "Use original sources.",
            "tool_packs": [tool_pack["reference"]],
        }
        await project_tools.update_project_config(skills, {"skills": [skill]})
        skill_pack = await project_tools.get_skill_pack(skills)

        project, _ = await harness(client, logged_in_headers)
        references = {"tool_packs": [tool_pack["reference"]], "skill_packs": [skill_pack["reference"]]}
        assert (await project_tools.update_project_config(project, references))["flows_updated"] == 1
        config = (await project_tools.get_project(project))["project_config"]
        assert {key: config[key] for key in references} == references

        target = tmp_path / "harness.lfpkg"
        exported = await project_tools.export_harness_candidate(project, str(target))
        assert exported["path"] == str(target.resolve())
        assert exported["bytes"] == target.stat().st_size
        assert target.read_bytes()[:2] == b"PK"
        assert exported["digest"]
        with pytest.raises(ValueError, match="already exists"):
            await project_tools.export_harness_candidate(project, str(target))
        assert target.stat().st_size == exported["bytes"]

    async def test_the_http_mount_never_writes_a_candidate_on_the_server(self, client, logged_in_headers, tmp_path):
        project, _ = await harness(client, logged_in_headers)
        target = tmp_path / "server.lfpkg"
        export = {"tool": "export_harness_candidate", "args": {"project_id": project, "path": str(target)}}
        # A JSON-string actions list reaches batch after the mount's per-action check, so the tool refuses itself.
        token = agentic_mcp.current_loopback_client_ctx.set(server._get_client())
        try:
            with pytest.raises(ToolError, match="not available inside Langflow"):
                await agentic_mcp.handle_call_tool("batch", {"actions": json.dumps([export])})
        finally:
            agentic_mcp.current_loopback_client_ctx.reset(token)
        assert not target.exists()

    async def test_a_saved_report_is_listed_and_read(self, client, logged_in_headers):
        project = (await project_tools.create_project("Reports", "agent-harness"))["id"]
        flow = await agent_flow(client, logged_in_headers, project, {"nodes": [], "edges": []}, name="Writer")
        source = SourceRecord(uri="fixture://study", title="Study", content="Original evidence.")
        report = SourcedReport(
            title="Findings",
            markdown=f"The study holds evidence. [@{source.id}]",
            execution=ArtifactExecution(flow_id=flow, run_id=uuid4(), node_id="report"),
            sources=(source,),
        )
        saved = await store_report(report, get_storage_service())

        page = await project_tools.list_reports(project)
        assert [item["id"] for item in page["items"]] == [str(saved.report.id)]
        read = await project_tools.get_report(project, flow, page["items"][0]["id"])
        assert SourcedReport.model_validate(read) == saved.report
        with pytest.raises(RuntimeError, match=r"\(404\): Report not found"):
            await project_tools.get_report(project, flow, str(uuid4()))
