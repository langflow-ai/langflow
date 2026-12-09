"""ListSlots / BindSlots / UpdateProjectConfig against the real app database, through the project routes.

The tools live in lfx.mcp.flow_builder_tools but are exercised here because they reach langflow through
late imports. The open flow and the caller are bound the way the Assistant service binds them each turn.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from langflow.agentic.services.assistant_service import _get_current_flow_summary
from langflow.agentic.services.open_project import NOT_FOUND, UNSAVED
from langflow.agentic.services.user_components_context import reset_current_user_id, set_current_user_id
from langflow.services.database.models.flow.model import Flow
from langflow.services.database.models.folder.model import Folder
from langflow.services.deps import session_scope
from lfx.mcp.flow_builder_tools import (
    BindSlots,
    ListSlots,
    UpdateProjectConfig,
    UseTemplate,
    get_working_flow,
    init_working_flow,
    reset_working_flow,
)
from lfx.projects.bindings import flow_revision

from tests.unit.api.test_request_validation_redaction import (
    _assert_session_scope_errors_are_captured,
    session_scope_log,  # noqa: F401 -- a fixture
)
from tests.unit.api.v1.test_project_config_write_through import agent_flow_data


@pytest.fixture
def open_flow():
    """Bind the caller and the open flow, with the saved flow as the working flow, as each Assistant turn starts."""

    async def open_(flow_id: str, user_id) -> None:
        set_current_user_id(str(user_id))
        flow = await stored(Flow, flow_id)
        init_working_flow({"name": flow.name, "data": flow.data}, flow_id)

    yield open_
    reset_working_flow()
    reset_current_user_id()


async def harness(client, headers, **agent_fields) -> tuple[str, str]:
    """A harness project whose Agent flow, created with ``agent_fields``, is selected. Created through the routes."""
    created = await client.post(
        "api/v1/projects/", json={"name": f"Harness {uuid4()}", "project_type": "agent-harness"}, headers=headers
    )
    project = created.json()["id"]
    flow = await client.post(
        "api/v1/flows/",
        json={"name": "Agent", "data": agent_flow_data(), "folder_id": project, **agent_fields},
        headers=headers,
    )
    agent = flow.json()["id"]
    saved = await client.patch(
        f"api/v1/projects/{project}", json={"project_config": {"agent_flow_id": agent}}, headers=headers
    )
    assert saved.status_code == 200, saved.text
    return project, agent


async def slot_flow(client, headers, project: str, field_name: str) -> str:
    """A flow from the field's baseline, saved in the project."""
    baseline = await client.post(
        f"api/v1/projects/{project}/flow-baseline", params={"field_name": field_name}, json={}, headers=headers
    )
    created = await client.post("api/v1/flows/", json=baseline.json(), headers=headers)
    return created.json()["id"]


async def stored(model, row_id: str):
    async with session_scope() as session:
        return await session.get(model, UUID(row_id))


async def call(component, **inputs) -> dict:
    component.set(**inputs)
    method = getattr(component, component.outputs[0].method)
    return (await method()).data


def edit_working_flow() -> None:
    """Change the working flow the way a canvas tool does, so it differs from the saved flow."""
    get_working_flow()["data"]["nodes"][0]["data"]["edited_by_the_assistant"] = True


def use_a_template() -> list[dict]:
    """Build the working flow from a starter template, as build_flow does, and return its nodes."""
    template = UseTemplate()
    template.set(template_name="Basic Prompting")
    built = template.use_template().data
    assert "error" not in built, built
    return get_working_flow()["data"]["nodes"]


def stub_agent(monkeypatch, act) -> None:
    """Behind the real streaming service, classify every request as build_flow and let the agent only ``act()``."""
    from langflow.agentic.services import assistant_service
    from langflow.agentic.services.flow_types import IntentResult

    async def classify_intent(**_kwargs):
        return IntentResult(intent="build_flow", translation="t")

    def agent(**_kwargs):
        async def run():
            await act()
            yield "token", "Done."
            yield "end", {"result": "Done."}

        return run()

    monkeypatch.setattr(assistant_service, "classify_intent", classify_intent)
    monkeypatch.setattr(assistant_service, "execute_flow_file_streaming", agent)


def fake_turn(monkeypatch, flow_id: str, act) -> None:
    """Replace the whole streaming pipeline of a headless run on ``flow_id`` with a turn that only ``act()``s."""
    from langflow.agentic.utils import assistant_runner

    def turn(**kwargs):
        async def events():
            set_current_user_id(kwargs["user_id"])
            try:
                await _get_current_flow_summary(flow_id, user_id=kwargs["user_id"])
                await act()
                yield 'data: {"event": "flow_update", "action": "configure"}\n\n'
                yield 'data: {"event": "complete", "data": {"result": "Done."}}\n\n'
            finally:
                reset_working_flow()
                reset_current_user_id()

        return events()

    monkeypatch.setattr(assistant_runner, "execute_flow_with_validation_streaming", turn)


async def run_headless(monkeypatch, user_id, flow_id: str) -> dict:
    """``run_assistant_and_persist`` on ``flow_id``, as the MCP ``run_assistant`` tool calls it, without a model."""
    from langflow.agentic.utils import assistant_runner
    from langflow.services.deps import get_settings_service

    context = SimpleNamespace(
        provider="OpenAI",
        model_name="gpt-4o",
        api_key_name=None,
        session_id="s",
        global_vars={"FLOW_ID": flow_id},
        max_retries=2,
    )

    async def resolve_context(*_args):
        return context

    monkeypatch.setattr(get_settings_service().settings, "custom_component_admin_only", False)
    monkeypatch.setattr(assistant_runner, "_resolve_assistant_context", resolve_context)
    async with session_scope() as session:
        return await assistant_runner.run_assistant_and_persist(
            session=session, user_id=user_id, instruction="Keep 7 messages", flow_id=flow_id
        )


async def test_a_slot_flow_is_bound_at_its_saved_revision_with_restore_points(
    client, logged_in_headers, open_flow, active_user
):
    project, agent = await harness(client, logged_in_headers)
    compaction = await slot_flow(client, logged_in_headers, project, "compaction")
    await open_flow(compaction, active_user.id)

    listed = await call(ListSlots())
    assert "- compaction (Compaction): one flow ending in CompactionResult. Bound: nothing." in listed["text"]

    saved = await call(BindSlots(), bindings=json.dumps([{"field_name": "compaction"}]))

    assert "error" not in saved, saved
    assert agent in saved["restore_version_ids"]
    assert saved["flows_updated"] >= 1
    assert "rewrote the open flow" not in saved["text"]
    binding = (await stored(Folder, project)).project_config["flow_bindings"]["compaction"]
    assert (binding["flow_id"], binding["revision"]) == (
        compaction,
        flow_revision((await stored(Flow, compaction)).data),
    )
    listed = await call(ListSlots())
    assert "Bound: the open flow." in listed["text"]
    (slot,) = [slot for slot in listed["slots"] if slot["field_name"] == "compaction"]
    assert slot["bindings"] == [binding]


async def test_a_runtime_control_reaches_the_open_agent_flow_and_says_so(
    client, logged_in_headers, open_flow, active_user
):
    project, agent = await harness(client, logged_in_headers)
    before = await stored(Flow, agent)
    await open_flow(agent, active_user.id)

    saved = await call(UpdateProjectConfig(), changes='{"n_messages": 7}')

    assert "error" not in saved, saved
    assert "rewrote the open flow" in saved["text"]
    after = await stored(Flow, agent)
    assert after.data["nodes"][0]["data"]["node"]["template"]["n_messages"]["value"] == 7
    assert after.version_token != before.version_token
    config = (await stored(Folder, project)).project_config
    assert (config["agent_flow_id"], config["n_messages"]) == (agent, 7)

    await call(UpdateProjectConfig(), changes='{"n_messages": null}')
    assert "n_messages" not in (await stored(Folder, project)).project_config


async def test_a_caller_outside_the_project_gets_not_found_and_nothing_is_saved(
    client, logged_in_headers, open_flow, user_two
):
    project, agent = await harness(client, logged_in_headers)
    before = (await stored(Folder, project)).project_config
    # A flow the caller owns, filed in a project the caller does not own.
    async with session_scope() as session:
        borrowed = Flow(name="Borrowed", user_id=user_two.id, folder_id=UUID(project), data={"nodes": [], "edges": []})
        session.add(borrowed)
        await session.commit()
        borrowed_id = str(borrowed.id)

    await open_flow(borrowed_id, user_two.id)
    for component, inputs in (
        (UpdateProjectConfig(), {"changes": '{"n_messages": 3}'}),
        (BindSlots(), {"bindings": '[{"field_name": "compaction"}]'}),
        (ListSlots(), {}),
    ):
        refused = await call(component, **inputs)
        assert refused["error"] == refused["text"] == NOT_FOUND
    await open_flow(agent, user_two.id)
    refused = await call(UpdateProjectConfig(), changes='{"n_messages": 3}')
    assert refused["error"] == NOT_FOUND
    assert (await stored(Folder, project)).project_config == before


async def test_bind_slots_needs_an_open_flow_and_known_item_keys(client, logged_in_headers, open_flow, active_user):
    project, _ = await harness(client, logged_in_headers)
    compaction = await slot_flow(client, logged_in_headers, project, "compaction")
    before = (await stored(Folder, project)).project_config

    unbound = await call(BindSlots(), bindings='[{"field_name": "compaction"}]')
    assert unbound["error"] == "Project tools need a saved flow open on the canvas."

    await open_flow(compaction, active_user.id)
    unknown = await call(BindSlots(), bindings='[{"field_name": "compaction", "timeout_seconds": 5}]')
    assert unknown["error"] == (
        "A binding takes field_name and flow_id, and optionally output_name, node_id and options "
        "(bindings.0.timeout_seconds: Extra inputs are not permitted)."
    )
    not_a_list = await call(BindSlots(), bindings='{"field_name": "compaction"}')
    assert not_a_list["error"].startswith("Pass bindings as a JSON list")
    assert (await stored(Folder, project)).project_config == before


async def test_the_toolkit_offers_the_project_tools():
    from langflow.agentic.flows.flow_builder_assistant import build_toolkit

    names = {tool.name for tool in await build_toolkit()}
    assert {"list_slots", "bind_slots", "update_project_config"} <= names


async def test_flow_bindings_change_only_through_bind_slots(client, logged_in_headers, open_flow, active_user):
    project, agent = await harness(client, logged_in_headers)
    before = (await stored(Folder, project)).project_config
    await open_flow(agent, active_user.id)

    refused = await call(UpdateProjectConfig(), changes='{"flow_bindings": {}, "n_messages": 3}')

    assert refused["error"] == "Not settings of this Agent Harness project: flow_bindings. Bind flows with bind_slots."
    assert (await stored(Folder, project)).project_config == before


async def test_only_the_types_fields_change_and_a_plain_project_has_none(
    client, logged_in_headers, open_flow, active_user
):
    project, agent = await harness(client, logged_in_headers)
    before = (await stored(Folder, project)).project_config
    await open_flow(agent, active_user.id)

    refused = await call(UpdateProjectConfig(), changes='{"n_messages": 3, "junk": 1, "agent_flow_id": null}')

    assert refused["error"].startswith(
        "Not settings of this Agent Harness project: agent_flow_id, junk. Its settings are system_prompt, model, "
    )
    assert (await stored(Folder, project)).project_config == before

    created = await client.post("api/v1/projects/", json={"name": f"Plain {uuid4()}"}, headers=logged_in_headers)
    plain = created.json()["id"]
    flow = await client.post(
        "api/v1/flows/",
        json={"name": "Chat", "data": {"nodes": [], "edges": []}, "folder_id": plain},
        headers=logged_in_headers,
    )
    await open_flow(flow.json()["id"], active_user.id)

    refused = await call(UpdateProjectConfig(), changes='{"n_messages": 3}')

    assert refused["error"] == "Not settings of this Flows project: n_messages."
    plain_project = await stored(Folder, plain)
    assert (plain_project.project_type, plain_project.project_config) == ("flows", None)


async def test_no_project_save_runs_in_a_turn_that_changed_the_open_flow(
    client, logged_in_headers, open_flow, active_user
):
    from langflow.api.v1.flows_helpers import _get_safe_flow_path
    from langflow.services.deps import get_storage_service

    project, agent = await harness(client, logged_in_headers, fs_path=f"{uuid4()}.json")
    compaction = await slot_flow(client, logged_in_headers, project, "compaction")
    before = (await stored(Folder, project)).project_config
    saved_agent = await stored(Flow, agent)
    agent_file = _get_safe_flow_path(saved_agent.fs_path, active_user.id, get_storage_service())
    file_before = await agent_file.read_text()
    await open_flow(agent, active_user.id)
    edit_working_flow()

    # The save would rewrite the open flow, and its file, over the change; the binding is of another flow.
    for component, inputs in (
        (UpdateProjectConfig(), {"changes": '{"n_messages": 9}'}),
        (BindSlots(), {"bindings": json.dumps([{"field_name": "compaction", "flow_id": compaction}])}),
    ):
        refused = await call(component, **inputs)
        assert refused["error"] == UNSAVED

    assert (await stored(Folder, project)).project_config == before
    assert (await stored(Flow, agent)).version_token == saved_agent.version_token
    assert await agent_file.read_text() == file_before


async def test_a_save_that_rewrites_the_open_flow_loads_it_into_the_working_flow(
    client, logged_in_headers, open_flow, active_user
):
    _, agent = await harness(client, logged_in_headers)
    await open_flow(agent, active_user.id)

    saved = await call(UpdateProjectConfig(), changes='{"n_messages": 7}')

    assert "later tool calls in this turn build on the saved version" in saved["text"]
    after = await stored(Flow, agent)
    working = get_working_flow()
    assert (working["data"]["nodes"], working["data"]["edges"]) == (after.data["nodes"], after.data["edges"])
    assert (working["name"], working["version_token"]) == ("Agent", str(after.version_token))


async def test_a_headless_run_saves_its_flow_after_a_project_tool_rewrote_it(
    client, logged_in_headers, active_user, monkeypatch
):
    project, agent = await harness(client, logged_in_headers)
    synced = {}

    async def save_then_edit():
        saved = await call(UpdateProjectConfig(), changes='{"n_messages": 7}')
        assert "rewrote the open flow" in saved["text"]
        synced["token"] = get_working_flow()["version_token"]
        edit_working_flow()

    fake_turn(monkeypatch, agent, save_then_edit)
    result = await run_headless(monkeypatch, active_user.id, agent)

    assert (result["flow_changed"], result["error"]) == (True, None)
    after = await stored(Flow, agent)
    agent_node = after.data["nodes"][0]["data"]
    assert (agent_node["node"]["template"]["n_messages"]["value"], agent_node["edited_by_the_assistant"]) == (7, True)
    assert str(after.version_token) != synced["token"]
    assert (await stored(Folder, project)).project_config["n_messages"] == 7


async def test_a_model_the_provider_policy_hides_is_refused(
    client, logged_in_headers, open_flow, active_user, monkeypatch
):
    from lfx.services import deps
    from lfx.services.model_provider_policy.service import ModelProviderPolicyService

    project, agent = await harness(client, logged_in_headers)
    before = (await stored(Folder, project)).project_config
    policy = ModelProviderPolicyService()
    policy.set_approved_provider_ids({"openai"})
    monkeypatch.setattr(deps, "get_model_provider_policy_service", lambda: policy)
    await open_flow(agent, active_user.id)

    model = [{"name": "claude-sonnet-4-5", "provider": "Anthropic"}]
    refused = await call(UpdateProjectConfig(), changes=json.dumps({"model": model}))

    assert refused["error"] == "The requested model provider is not available"
    assert (await stored(Folder, project)).project_config == before


async def test_a_headless_run_saves_a_flow_built_after_a_project_tool_rewrote_it(
    client, logged_in_headers, active_user, monkeypatch
):
    _, agent = await harness(client, logged_in_headers)
    built = {}

    async def save_then_build():
        await call(UpdateProjectConfig(), changes='{"n_messages": 7}')
        built["nodes"] = use_a_template()

    fake_turn(monkeypatch, agent, save_then_build)
    result = await run_headless(monkeypatch, active_user.id, agent)

    assert (result["flow_changed"], result["error"]) == (True, None)
    assert (await stored(Flow, agent)).data["nodes"] == built["nodes"]


async def test_a_project_save_is_the_action_of_a_build_turn(client, logged_in_headers, active_user, monkeypatch):
    from langflow.agentic.services.assistant_service import execute_flow_with_validation_streaming

    project, agent = await harness(client, logged_in_headers)
    saves = []

    async def save():
        saves.append(await call(UpdateProjectConfig(), changes='{"n_messages": 7}'))

    stub_agent(monkeypatch, save)
    events = [
        event
        async for event in execute_flow_with_validation_streaming(
            flow_filename="LangflowAssistant",
            input_value="Change the harness to keep 7 messages",
            global_variables={"FLOW_ID": agent},
            max_retries=2,
            user_id=str(active_user.id),
        )
    ]

    assert [saved.get("error") for saved in saves] == [None]
    assert '"event": "complete"' in events[-1]
    assert not [event for event in events if '"retrying"' in event or '"event": "error"' in event]
    assert (await stored(Folder, project)).project_config["n_messages"] == 7


async def test_a_headless_build_turn_that_only_saves_the_project_succeeds(
    client, logged_in_headers, active_user, monkeypatch
):
    project, agent = await harness(client, logged_in_headers)
    saves = []

    async def save():
        saves.append(await call(UpdateProjectConfig(), changes='{"n_messages": 7}'))

    stub_agent(monkeypatch, save)
    result = await run_headless(monkeypatch, active_user.id, agent)

    assert (result["flow_changed"], result["error"], len(saves)) == (False, None, 1)
    assert (await stored(Folder, project)).project_config["n_messages"] == 7


async def test_a_model_value_the_provider_check_cannot_read_is_refused(
    client, logged_in_headers, open_flow, active_user
):
    project, agent = await harness(client, logged_in_headers)
    before = (await stored(Folder, project)).project_config
    await open_flow(agent, active_user.id)

    for model in ("gpt-4o", [{"name": "gpt-4o"}], []):
        refused = await call(UpdateProjectConfig(), changes=json.dumps({"model": model}))
        assert refused["error"].startswith("model takes a list of models that each name a provider"), model

    assert (await stored(Folder, project)).project_config == before


async def test_expected_refusals_are_not_logged_as_session_errors(
    client,
    logged_in_headers,
    open_flow,
    active_user,
    user_two,
    session_scope_log,  # noqa: F811
):
    _, agent = await harness(client, logged_in_headers)
    await open_flow(agent, active_user.id)
    refusals = [
        await call(UpdateProjectConfig(), changes='{"junk": 1}'),
        await call(UpdateProjectConfig(), changes='{"model": "gpt-4o"}'),
        await call(BindSlots(), bindings=json.dumps([{"field_name": "compaction", "flow_id": agent}])),
    ]
    edit_working_flow()
    refusals.append(await call(UpdateProjectConfig(), changes='{"n_messages": 3}'))
    await open_flow(agent, user_two.id)
    refusals.append(await call(ListSlots()))

    assert all("error" in refused for refused in refusals), refusals
    assert session_scope_log.getvalue() == ""
    await _assert_session_scope_errors_are_captured(session_scope_log)
