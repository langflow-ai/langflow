"""Tests for _get_current_flow_summary ownership + error isolation.

Covers reviewer findings:
- I2: the canvas-context loader must never load a flow the caller does not
  own (IDOR — another user's flow structure leaking into the prompt).
- I5: a malformed flow_id must be distinguished from an operational DB
  failure — it is "no context", not an error, and must not hit the DB.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from uuid import uuid4

from langflow.agentic.services import assistant_service
from langflow.agentic.services.open_project import project_context
from langflow.services.database.models.flow.model import Flow
from langflow.services.database.models.folder.model import Folder
from lfx.projects.bindings import flow_revision
from lfx.projects.registry import get_slot
from lfx.services.deps import session_scope


class _FakeFlow:
    def __init__(self, *, user_id, data, name="Canvas"):
        self.user_id = user_id
        self.data = data
        self.name = name


class _FakeSession:
    def __init__(self, flow):
        self._flow = flow

    async def get(self, model, _pk):
        # Only the flow row exists: no caller row, so these summaries never reach a project.
        return self._flow if model is Flow else None


def _patch_session(monkeypatch, flow, *, entered_flag=None):
    @asynccontextmanager
    async def _scope():
        if entered_flag is not None:
            entered_flag.append(True)
        yield _FakeSession(flow)

    monkeypatch.setattr("lfx.services.deps.session_scope", _scope)


class TestFlowSummaryOwnership:
    async def test_should_return_none_when_flow_belongs_to_another_user(self, monkeypatch):
        # Arrange — flow owned by user B, requested by user A.
        owner_b = uuid4()
        caller_a = str(uuid4())
        flow = _FakeFlow(user_id=owner_b, data={"nodes": [], "edges": []})
        _patch_session(monkeypatch, flow)

        init_calls: list = []
        monkeypatch.setattr(
            assistant_service,
            "init_working_flow",
            lambda *a, **k: init_calls.append((a, k)),
        )

        # Act
        result = await assistant_service._get_current_flow_summary(str(uuid4()), user_id=caller_a)

        # Assert — no cross-user canvas leaked, and the working flow was NOT seeded.
        assert result is None
        assert init_calls == []

    async def test_should_return_summary_when_caller_owns_the_flow(self, monkeypatch):
        owner = uuid4()
        flow = _FakeFlow(user_id=owner, data={"nodes": [], "edges": []})
        _patch_session(monkeypatch, flow)
        monkeypatch.setattr(assistant_service, "init_working_flow", lambda *_a, **_k: None)
        monkeypatch.setattr(assistant_service, "flow_to_spec_summary", lambda _d: "SUMMARY")

        result = await assistant_service._get_current_flow_summary(str(uuid4()), user_id=str(owner))

        assert result == "SUMMARY"


class TestFlowSummaryBadUuid:
    async def test_should_skip_context_without_db_call_when_flow_id_is_not_a_uuid(self, monkeypatch):
        entered: list = []
        _patch_session(monkeypatch, _FakeFlow(user_id=uuid4(), data={}), entered_flag=entered)

        result = await assistant_service._get_current_flow_summary("not-a-uuid", user_id=str(uuid4()))

        # Malformed id → no context, and the DB session must never be opened.
        assert result is None
        assert entered == []


class TestFlowSummaryHardCap:
    """Token-budget safety net: very large canvases must not blow per-turn cost.

    ``flow_to_spec_summary`` is best-effort terse, but edge cases (50+ nodes,
    long sticky notes, big custom-component code) can produce multi-kB
    summaries. The summary is re-sent on every LLM turn, so an unbounded one
    multiplies cost geometrically. The hard cap is the safety net; the truncation
    marker tells the agent (and any human reading logs) that data was clipped.
    """

    async def test_should_truncate_when_summary_exceeds_max_chars(self, monkeypatch):
        from langflow.agentic.services.flow_types import MAX_CANVAS_SUMMARY_CHARS

        owner = uuid4()
        flow = _FakeFlow(user_id=owner, data={"nodes": [], "edges": []})
        _patch_session(monkeypatch, flow)
        monkeypatch.setattr(assistant_service, "init_working_flow", lambda *_a, **_k: None)
        # Simulate a canvas summary that overshoots the cap by 5x.
        big_summary = "X" * (MAX_CANVAS_SUMMARY_CHARS * 5)
        monkeypatch.setattr(assistant_service, "flow_to_spec_summary", lambda _d: big_summary)

        result = await assistant_service._get_current_flow_summary(str(uuid4()), user_id=str(owner))

        assert result is not None
        assert len(result) <= MAX_CANVAS_SUMMARY_CHARS + len("\n... [truncated]")
        assert result.endswith("[truncated]"), "expected truncation marker so the agent knows data was clipped"

    async def test_should_pass_through_when_summary_is_within_cap(self, monkeypatch):
        from langflow.agentic.services.flow_types import MAX_CANVAS_SUMMARY_CHARS

        owner = uuid4()
        flow = _FakeFlow(user_id=owner, data={"nodes": [], "edges": []})
        _patch_session(monkeypatch, flow)
        monkeypatch.setattr(assistant_service, "init_working_flow", lambda *_a, **_k: None)
        small_summary = "Y" * (MAX_CANVAS_SUMMARY_CHARS - 1)
        monkeypatch.setattr(assistant_service, "flow_to_spec_summary", lambda _d: small_summary)

        result = await assistant_service._get_current_flow_summary(str(uuid4()), user_id=str(owner))

        # Under-cap summaries must be byte-identical: no truncation marker, no clipping.
        assert result == small_summary


FLOW_ID = "5f0c1d2e-0000-4000-8000-000000000001"
COMPACTION_HINT = "Connect one Compaction Input to a terminal CompactionResult and configure required inputs."


def _slot_data(slot: str, field_name: str) -> dict:
    return {
        "nodes": [{"id": "n1", "data": {"type": "X"}}],
        "edges": [],
        "harness_contract": {"slot": slot, "field_name": field_name},
    }


def _binding(revision: str, flow_id: str = FLOW_ID) -> dict:
    return {"flow_id": flow_id, "node_id": "n1", "output_name": "result", "revision": revision}


class TestProjectContext:
    """The project block of the canvas reference, built without a database."""

    def test_a_slot_flow_bound_at_its_current_revision(self):
        data = _slot_data("Compactor", "compaction")
        config = {"flow_bindings": {"compaction": _binding(flow_revision(data))}}

        block = project_context(
            name="Research", project_type="agent-harness", config=config, flow_id=FLOW_ID, data=data
        )

        assert block == (
            'Project: "Research" (Agent Harness)\n'
            "Slot: this flow fills Compaction (project field compaction). "
            f"It must end in a CompactionResult output. {COMPACTION_HINT}\n"
            "Binding: the project binds this flow at its current revision."
        )

    def test_a_hook_flow_bound_at_an_older_revision(self):
        data = _slot_data("Hook", "hooks")
        config = {"flow_bindings": {"hooks": [_binding("other", flow_id="another-flow"), _binding("old")]}}

        block = project_context(
            name="Research", project_type="agent-harness", config=config, flow_id=FLOW_ID, data=data
        )

        assert block.splitlines()[-1] == (
            "Binding: the project binds an older revision of this flow. "
            "The harness page asks the user to review the new one."
        )

    def test_a_slot_flow_the_project_does_not_bind(self):
        data = _slot_data("Compactor", "compaction")
        config = {"flow_bindings": {"compaction": _binding(flow_revision(data), flow_id="another-flow")}}

        block = project_context(
            name="Research", project_type="agent-harness", config=config, flow_id=FLOW_ID, data=data
        )

        assert block.splitlines()[-1] == "Binding: the project does not bind this flow."

    def test_the_agent_flow_takes_its_settings_from_the_harness(self):
        data = {"nodes": [], "edges": []}

        block = project_context(
            name="Research", project_type="agent-harness", config={"agent_flow_id": FLOW_ID}, flow_id=FLOW_ID, data=data
        )

        assert block == (
            'Project: "Research" (Agent Harness)\n'
            "Agent flow: this is the project's Agent flow. Its Instructions, model, tools and runtime controls "
            "come from the harness settings, so canvas edits to them drift from the project."
        )

    def test_a_plain_flows_project_gives_only_its_name_and_type(self):
        block = project_context(
            name="My Projects", project_type="flows", config=None, flow_id=FLOW_ID, data={"nodes": [], "edges": []}
        )

        assert block == 'Project: "My Projects" (Flows)'

    def test_an_unregistered_slot_gives_only_the_project(self):
        data = _slot_data("NotASlot", "compaction")

        block = project_context(
            name="Research", project_type="agent-harness", config={"flow_bindings": {}}, flow_id=FLOW_ID, data=data
        )

        assert block == 'Project: "Research" (Agent Harness)'

    def test_a_plugin_type_field_reads_its_saved_binding(self):
        data = _slot_data("Compactor", "summarizer")
        config = {"flow_bindings": {"summarizer": _binding(flow_revision(data))}}

        block = project_context(name="Lab", project_type="test-research", config=config, flow_id=FLOW_ID, data=data)

        assert block.splitlines()[1:] == [
            "Slot: this flow fills Compaction (project field summarizer). "
            f"It must end in a CompactionResult output. {COMPACTION_HINT}",
            "Binding: the project binds this flow at its current revision.",
        ]


async def _save_compaction_flow(*, flow_owner, project_owner, field_name="compaction", binding=None) -> str:
    """Save a stamped Compaction baseline in a harness project that binds it, by default at its current revision."""
    slot = get_slot("Compactor")
    data = slot.build_baseline()["data"]
    data["harness_contract"] = {"slot": slot.name, "field_name": field_name}
    flow_id = uuid4()
    if binding is None:
        binding = _binding(flow_revision(data), flow_id=str(flow_id))
    async with session_scope() as session:
        project = Folder(
            name=f"Research {flow_id}",
            user_id=project_owner,
            project_type="agent-harness",
            project_config={"flow_bindings": {"compaction": binding}},
        )
        session.add(project)
        await session.flush()
        session.add(Flow(id=flow_id, name="Compaction", user_id=flow_owner, folder_id=project.id, data=data))
        await session.commit()
    return str(flow_id)


class TestFlowSummaryProjectBlock:
    async def test_should_name_the_slot_and_binding_of_a_flow_in_the_callers_harness(self, active_user):
        flow_id = await _save_compaction_flow(flow_owner=active_user.id, project_owner=active_user.id)

        summary = await assistant_service._get_current_flow_summary(flow_id, user_id=str(active_user.id))

        assert summary is not None
        assert summary.startswith('Project: "Research ')
        assert "Slot: this flow fills Compaction (project field compaction)." in summary
        assert "Binding: the project binds this flow at its current revision." in summary
        assert "components:" in summary

    async def test_should_omit_the_project_block_when_the_caller_does_not_own_the_project(self, active_user, user_two):
        flow_id = await _save_compaction_flow(flow_owner=active_user.id, project_owner=user_two.id)

        summary = await assistant_service._get_current_flow_summary(flow_id, user_id=str(active_user.id))

        assert summary is not None
        assert "Project:" not in summary
        assert "components:" in summary

    async def test_should_keep_the_summary_when_the_stamp_names_no_usable_field(self, active_user):
        flow_id = await _save_compaction_flow(
            flow_owner=active_user.id, project_owner=active_user.id, field_name=["compaction"]
        )

        summary = await assistant_service._get_current_flow_summary(flow_id, user_id=str(active_user.id))

        assert summary is not None
        assert summary.startswith('Project: "Research ')
        assert "Slot:" not in summary
        assert "components:" in summary

    async def test_should_keep_the_summary_when_a_saved_binding_is_malformed(self, active_user):
        flow_id = await _save_compaction_flow(
            flow_owner=active_user.id, project_owner=active_user.id, binding="not a binding"
        )

        summary = await assistant_service._get_current_flow_summary(flow_id, user_id=str(active_user.id))

        assert summary is not None
        assert "Project:" not in summary
        assert "components:" in summary
