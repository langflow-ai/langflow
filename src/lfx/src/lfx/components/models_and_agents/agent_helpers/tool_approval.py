"""Resolve harness tool policy and bridge agent interrupts to the shared HITL pause contract.

Approvals use the same cards and resume route as Human Input nodes. Each current pause
is matched by its checkpoint interrupt ID; legacy value-only helpers remain available
for Agent code frozen into older saved flows.

The card, the decision lookup, the resume value and the job saver are module functions, so a
component that runs tool calls without being an Agent asks and resumes the same way. The
mixin methods delegate to them, because Agent code frozen in saved flows calls the methods.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from lfx.schema.message import Message

HUMAN_INPUT_REQUIRED = "human_input_required"
KIND_TOOL_APPROVAL = "tool_approval"
DECISION_LABELS = {"approve": "Approve", "edit": "Edit", "reject": "Reject", "respond": "Respond"}


def tool_defaults_interrupt_on(tools: list) -> dict[str, dict[str, Any]]:
    """Each tool's own approval decisions, as a tool-approval middleware's ``interrupt_on``.

    A tool carries ``approval_actions`` (a subset of approve/edit/reject/respond) in its metadata. A non-empty
    list gates that tool, and its card offers exactly those decisions. A tool without any is not gated.
    """
    gated: dict[str, dict[str, Any]] = {}
    for tool in tools:
        name = getattr(tool, "name", None)
        actions = (getattr(tool, "metadata", None) or {}).get("approval_actions")
        if name and actions:
            gated[name] = {"allowed_decisions": list(actions)}
    return gated


def blob_store():
    """The INJECTED checkpoint service (DB-backed in the Langflow runtime, in-memory standalone).

    Injected so lfx never imports langflow.
    """
    from lfx.graph.checkpoint.store import default_checkpoint_store
    from lfx.services.deps import get_checkpoint_service

    try:
        store = get_checkpoint_service()
    except Exception:  # noqa: BLE001
        store = None
    return store or default_checkpoint_store()


def job_saver(job_id: str | None, thread_id: str, kind: str, store, load_blob=None, *, resume: bool = True):
    """A LangGraph saver that keeps one blob, ``kind``, in the job ``job_id``.

    The saver keeps only the latest checkpoint, so each state that can pause needs its own kind. A nested
    run's job is its parent's, so job retention and erasure delete the state with that job. A component built
    outside a run has no job, so the run's thread ``thread_id`` stands in.
    """
    from lfx.components.models_and_agents.agent_helpers.job_checkpoint_saver import JobCheckpointSaver

    return JobCheckpointSaver(
        job_id or thread_id, store.save_blob, load_blob or store.load_blob, kind=kind, resume=resume
    )


def approval_request(
    vertex_id: str, thread_id: str | None, value: dict[str, Any], interrupt_id: str | None = None
) -> dict[str, Any]:
    """Translate a HumanInTheLoopMiddleware interrupt into the HITL pause request of vertex ``vertex_id``.

    Reuses the same ``request_id``/``options``/``allowed_decisions`` contract as the
    HumanInput node so the persisted card, resume route, and frontend treat an agent
    tool-approval pause exactly like a node pause. The interrupt id is appended as a
    per-pause nonce: one agent can pause multiple times in a run, and without it a
    stale resume for approval N would be accepted while approval N+1 is pending.
    """
    from lfx.graph.checkpoint.request_ids import interrupt_request_id, vertex_request_id

    action_requests = value.get("action_requests") or []
    review_configs = value.get("review_configs") or []
    allowed: list[str] = []
    for config in review_configs:
        for decision in config.get("allowed_decisions") or []:
            if decision not in allowed:
                allowed.append(decision)
    first = action_requests[0] if action_requests else {}
    # Agent code saved before Permission flows gets LangChain's default description, which repeats the
    # call outside the code block.
    langchain_call = f"\n\nTool: {first.get('name')}\nArgs: {first.get('args')}"
    reason = (first.get("description") or "").removesuffix(langchain_call) or "Approve the agent's next action?"
    calls = []
    for req in action_requests:
        text = json.dumps({"name": req.get("name"), "args": req.get("args")}, indent=2, ensure_ascii=False, default=str)
        # Invisible and direction-changing characters are escaped, so the card shows every character that runs.
        text = "".join(c if c.isprintable() or c == "\n" else json.dumps(c)[1:-1] for c in text)
        # The arguments are model output, so they go in a code block. A line of indented JSON never
        # starts with a backtick, so no argument value can close the fence.
        calls.append("```json\n" + text + "\n```")
    base_request_id = vertex_request_id(vertex_id, thread_id)
    return {
        "request_id": interrupt_request_id(base_request_id, interrupt_id) if interrupt_id else base_request_id,
        "kind": KIND_TOOL_APPROVAL,
        "prompt": "\n\n".join([reason, *calls]),
        "options": [{"action_id": d, "label": DECISION_LABELS.get(d, d.title())} for d in allowed],
        "allowed_decisions": allowed,
        "action_requests": action_requests,
    }


def own_decision_keys(graph, vertex_id: str, thread_id: str) -> list[str]:
    """Injected decision keys that target the vertex's pauses in thread ``thread_id`` (any pause nonce).

    A nested run's decisions (``vertex_id:thread_id:nested:...``) target the vertex too, so they are included.
    """
    from lfx.graph.checkpoint.request_ids import request_id_targets_vertex

    decisions = getattr(graph, "human_input_decisions", None)
    if not isinstance(decisions, dict):
        return []
    return [key for key in decisions if request_id_targets_vertex(str(key), vertex_id, thread_id)]


def injected_decision(graph, vertex_id: str, thread_id: str, interrupt_id: str | None = None) -> dict[str, Any] | None:
    """Human decision for the vertex's pending approval, injected on resume.

    Nonce-keyed decisions must match the pending interrupt exactly; the bare
    ``component:thread`` key is only honored for checkpoints written before the
    nonce existed, so an earlier approval's answer can never satisfy a later pause.

    Callers with no ``interrupt_id`` (saved flows freeze pre-nonce agent code)
    get the lone nonce-keyed decision for this thread, never a guess between
    several, so a stale answer still cannot satisfy a later pause.
    """
    from lfx.graph.checkpoint.request_ids import interrupt_request_id, vertex_request_id

    decisions = getattr(graph, "human_input_decisions", None)
    if not isinstance(decisions, dict):
        return None
    own = vertex_request_id(vertex_id, thread_id)
    if interrupt_id:
        return decisions.get(interrupt_request_id(own, interrupt_id))
    bare_match = decisions.get(own)
    if bare_match is not None:
        return bare_match
    nonced = own_decision_keys(graph, vertex_id, thread_id)
    return decisions[nonced[0]] if len(nonced) == 1 else None


def to_langgraph_decision(decision: dict[str, Any], action_request: dict[str, Any]) -> dict[str, Any]:
    """Translate one HITL action_id into the middleware's resume Decision shape."""
    action_id = decision.get("action_id")
    values = decision.get("values") or {}
    if action_id == "edit":
        return {
            "type": "edit",
            "edited_action": {"name": action_request.get("name"), "args": values.get("args", values)},
        }
    if action_id == "reject":
        return {"type": "reject", "message": values.get("message", "")}
    if action_id == "respond":
        return {"type": "respond", "message": values.get("message") or values.get("response") or ""}
    if action_id == "approve":
        return {"type": "approve"}
    msg = f"Unknown tool approval decision: {action_id!r}"
    raise ValueError(msg)


def resume_decisions(decision: dict[str, Any], action_requests: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One Decision per interrupted tool call (count must match), all from the human pick."""
    count = max(len(action_requests), 1)
    return [
        to_langgraph_decision(decision, action_requests[i] if i < len(action_requests) else {}) for i in range(count)
    ]


def resume_value(decision: dict[str, Any], value: dict[str, Any]) -> dict[str, Any]:
    """The answer to one interrupt: the human's decision, and the reviewed call when there is one."""
    actions = value.get("action_requests") or []
    resume: dict[str, Any] = {"decisions": resume_decisions(decision, actions)}
    if len(actions) == 1 and actions[0].get("tool_call_id"):
        resume["reviewed_action"] = actions[0]
    return resume


def request_approval(component, request: dict[str, Any]) -> None:
    """Request a pause of the component's run carrying the tool-approval request, mirroring HumanInput.

    The actual suspend happens at the next ``check_and_handle_pause`` (start of the
    following ``build_vertices``), so the component's vertex finishes first.
    """
    component.graph.request_pause(reason=HUMAN_INPUT_REQUIRED, data=request)
    component.status = "Awaiting human approval"


class ToolApprovalMixin:
    """Tool-call approval interrupt/resume behavior for AgentComponent (LE-1447)."""

    def _agent_thread_id(self) -> str | None:
        """Per-run thread id for the agent HITL checkpoint (run_id, not session_id)."""
        run_id = getattr(getattr(self, "graph", None), "run_id", None)
        return str(run_id) if run_id else None

    def _gated_thread_id(self) -> str | None:
        """The run's thread when a tool of this Agent is gated, else None: whether its run needs a saver."""
        thread_id = self._agent_thread_id()
        return thread_id if thread_id and self._gated_interrupt_on() else None

    def _build_agent_checkpointer(self):
        """Durable saver for a gated agent run, else None (no checkpointer overhead)."""
        thread_id = self._gated_thread_id()
        if thread_id is None:
            return None
        from lfx.components.models_and_agents.agent_helpers.job_checkpoint_saver import LEGACY_KIND, agent_state_kind

        store = blob_store()
        # Only a resume continues the stored thread: a Loop body runs this Agent again under the same run id.
        resume = self._has_candidate_decision(thread_id)
        load_blob = store.load_blob
        if resume:
            # A run paused before each Agent had its own blob kept the paused Agent's state in the run's one blob.
            async def load_blob(job_id: str, kind: str) -> str | None:
                return await store.load_blob(job_id, kind) or await store.load_blob(thread_id, LEGACY_KIND)

        # One blob per Agent, so the next Agent never gets the previous one's finished run.
        # A component built outside a run has a placeholder graph, which has no job_id.
        job_id = getattr(self.graph, "job_id", None)
        return job_saver(job_id, thread_id, agent_state_kind(thread_id, self._id), store, load_blob, resume=resume)

    def _loop_batch_savers(self):
        """The savers for the tool batches of this Agent's loop flow, else None when no tool is gated.

        Each batch keeps its own blob in the Agent's job, because a saver keeps only the latest checkpoint, under a
        ``loop:`` kind the Agent's own ``agent:`` kinds never use.
        """
        thread_id = self._gated_thread_id()
        if thread_id is None:
            return None
        store = blob_store()
        # A component built outside a run has a placeholder graph, which has no job_id.
        job_id = getattr(self.graph, "job_id", None)
        return lambda name: job_saver(job_id, thread_id, f"loop:{name}", store)

    def _gated_interrupt_on(self) -> dict[str, dict[str, Any]]:
        """Combine the harness policy with each tool's selected approval decisions.

        Tool defaults gate the tools with their own decisions (``tool_defaults_interrupt_on``). Ask adds an
        approve/reject gate to otherwise ungated tools; deny never requests approval.
        """
        from lfx.projects.builtin_slots import PERMISSION_GATE

        # Any custom decision may ask at runtime, so every connected tool needs a
        # resumable path. Flow approval still honors each tool's own review choices.
        binding = PERMISSION_GATE.parse_binding(getattr(self, "permission_binding", ""))
        policy = "ask" if binding else getattr(self, "tool_policy", "tool_defaults")
        if policy == "deny":
            return {}
        gated = tool_defaults_interrupt_on(self.tools or [])
        if policy == "ask":
            names = [name for tool in self.tools or [] if (name := getattr(tool, "name", None))]
            gated = {name: gated.get(name) or {"allowed_decisions": ["approve", "reject"]} for name in names}
        return gated

    def _map_interrupt_to_request(self, value: dict[str, Any], interrupt_id: str | None = None) -> dict[str, Any]:
        """Translate a HumanInTheLoopMiddleware interrupt into this Agent's HITL pause request."""
        return approval_request(self._id, self._agent_thread_id(), value, interrupt_id)

    async def _read_pending_interrupt(self, agent, config: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
        """Return (raw interrupt value, interrupt id) from the snapshot, or (None, None)."""
        snapshot = await agent.aget_state(config)
        tasks = getattr(snapshot, "tasks", None) or []
        # Parallel tool tasks can retain their old interrupt write after producing
        # a result. The snapshot-wide list includes those resolved interrupts too.
        interrupts = (
            [
                item
                for task in tasks
                if getattr(task, "result", None) is None
                for item in (getattr(task, "interrupts", None) or [])
            ]
            if tasks
            else (getattr(snapshot, "interrupts", None) or [])
        )
        if not interrupts:
            return None, None
        first = interrupts[0]
        value = getattr(first, "value", None)
        interrupt_id = getattr(first, "id", None) or getattr(first, "interrupt_id", None)
        return (value if isinstance(value, dict) else None), (str(interrupt_id) if interrupt_id else None)

    async def _read_pending_interrupt_value(self, agent, config: dict[str, Any]) -> dict[str, Any] | None:
        """Value-only variant kept for agent code frozen in saved flows (pre-nonce)."""
        value, _ = await self._read_pending_interrupt(agent, config)
        return value

    def _pending_interrupt_getter(self, agent, config: dict[str, Any]):
        """Closure that reports the agent's pending tool-approval request, or None.

        Called after the event stream drains; the interrupt has by then been written to
        the checkpointer, so the state snapshot carries it.
        """

        async def _get() -> dict[str, Any] | None:
            value, interrupt_id = await self._read_pending_interrupt(agent, config)
            return self._map_interrupt_to_request(value, interrupt_id) if value else None

        return _get

    def _has_candidate_decision(self, thread_id: str) -> bool:
        """Whether any injected decision targets this agent's thread (any pause nonce)."""
        return bool(own_decision_keys(self.graph, self._id, thread_id))

    def _injected_agent_decision(self, thread_id: str, interrupt_id: str | None = None) -> dict[str, Any] | None:
        """Human decision for this agent's pending approval, injected on resume (see ``injected_decision``)."""
        return injected_decision(self.graph, self._id, thread_id, interrupt_id)

    @staticmethod
    def _to_langgraph_decision(decision: dict[str, Any], action_request: dict[str, Any]) -> dict[str, Any]:
        """Translate one HITL action_id into the middleware's resume Decision shape."""
        return to_langgraph_decision(decision, action_request)

    async def _agent_stream_input(self, agent, config, input_dict):
        """Read the checkpoint before resuming; a stale response never restarts the model."""
        from langgraph.types import Command

        thread_id = self._agent_thread_id()
        value, interrupt_id = await self._read_pending_interrupt(agent, config)
        if not value:
            if self._has_candidate_decision(thread_id):
                msg = "No pending tool approval matches this response. Reload the run before continuing."
                raise ValueError(msg)
            return input_dict
        decision = self._injected_agent_decision(thread_id, interrupt_id)
        if decision is None:
            # None re-exposes existing interrupts without adding another user message
            # or resolving any tool. The existing pause handler renders the current card.
            return None
        resume = resume_value(decision, value)
        return Command(resume={interrupt_id: resume} if interrupt_id else resume)

    def _build_resume_decisions(
        self, decision: dict[str, Any], action_requests: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """One Decision per interrupted tool call (count must match), all from the human pick."""
        return resume_decisions(decision, action_requests)

    def _suspend_for_tool_approval(self, request: dict[str, Any], agent_message: Message) -> Message:
        """Request a graph pause carrying the tool-approval request, mirroring HumanInput.

        Returning the partial message lets this vertex finish before the run suspends.
        """
        request_approval(self, request)
        # The graph's terminal event can mark the message complete before the
        # interrupt is inspected. Downstream artifact writers must see a partial run.
        agent_message.properties.state = "partial"
        return agent_message
