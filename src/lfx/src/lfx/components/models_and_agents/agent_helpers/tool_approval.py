"""Resolve harness tool policy and bridge agent interrupts to the shared HITL pause contract.

Approvals use the same cards and resume route as Human Input nodes. Each current pause
is matched by its checkpoint interrupt ID; legacy value-only helpers remain available
for Agent code frozen into older saved flows.
"""

from __future__ import annotations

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


class ToolApprovalMixin:
    """Tool-call approval interrupt/resume behavior for AgentComponent (LE-1447)."""

    _id: str  # the host Component's vertex id
    tools: Any  # the host Agent's tools input, read through Component.__getattr__

    def _agent_thread_id(self) -> str | None:
        """Per-run thread id for the agent HITL checkpoint (run_id, not session_id)."""
        run_id = getattr(getattr(self, "graph", None), "run_id", None)
        return str(run_id) if run_id else None

    def _build_agent_checkpointer(self):
        """Durable saver for a gated agent run, else None (no checkpointer overhead).

        The blob store is the INJECTED checkpoint service (DB-backed in the Langflow
        runtime, in-memory standalone) so lfx never imports langflow.
        """
        thread_id = self._agent_thread_id()
        if not thread_id or not self._gated_interrupt_on():
            return None
        from lfx.components.models_and_agents.agent_helpers.job_checkpoint_saver import (
            LEGACY_KIND,
            JobCheckpointSaver,
            agent_state_kind,
        )
        from lfx.graph.checkpoint.store import default_checkpoint_store
        from lfx.services.deps import get_checkpoint_service

        try:
            store = get_checkpoint_service()
        except Exception:  # noqa: BLE001
            store = None
        store = store or default_checkpoint_store()
        # Only a resume continues the stored thread: a Loop body runs this Agent again under the same run id.
        resume = self._has_candidate_decision(thread_id)

        # A run paused before each Agent had its own blob kept the paused Agent's state in the run's one blob.
        async def load_blob(job_id: str, kind: str) -> str | None:
            return await store.load_blob(job_id, kind) or await store.load_blob(thread_id, LEGACY_KIND)

        # One blob per Agent: the saver keeps only the latest checkpoint, so with a shared blob an Agent that
        # finishes after another one pauses would replace the paused Agent's pending approval. A nested run's
        # job is its parent's, so job retention and erasure delete the state with that job.
        # A component built outside a run has a placeholder graph, which has no job.
        job_id = getattr(getattr(self, "graph", None), "job_id", None) or thread_id
        return JobCheckpointSaver(
            job_id, store.save_blob, load_blob, kind=agent_state_kind(thread_id, self._id), resume=resume
        )

    def _gated_interrupt_on(self) -> dict[str, dict[str, Any]]:
        """Combine the harness policy with each tool's selected approval decisions.

        Tool defaults gate the tools with their own decisions (``tool_defaults_interrupt_on``). Ask adds an
        approve/reject gate to otherwise ungated tools; deny never requests approval.
        """
        from lfx.projects.permissions import parse_permission_binding

        # Any custom decision may ask at runtime, so every connected tool needs a
        # resumable path. Flow approval still honors each tool's own review choices.
        binding = parse_permission_binding(getattr(self, "permission_binding", ""))
        policy = "ask" if binding else getattr(self, "tool_policy", "tool_defaults")
        if policy == "deny":
            return {}
        gated = tool_defaults_interrupt_on(self.tools or [])
        if policy == "ask":
            names = [name for tool in self.tools or [] if (name := getattr(tool, "name", None))]
            gated = {name: gated.get(name) or {"allowed_decisions": ["approve", "reject"]} for name in names}
        return gated

    def _map_interrupt_to_request(self, value: dict[str, Any], interrupt_id: str | None = None) -> dict[str, Any]:
        """Translate a HumanInTheLoopMiddleware interrupt into the HITL pause request.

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
        calls = ", ".join(str(req.get("name")) for req in action_requests if req.get("name"))
        prompt = action_requests[0].get("description") if action_requests else ""
        # _agent_thread_id() is None without a run id; str() keeps the "None" that release's f-string wrote.
        base_request_id = vertex_request_id(self._id, str(self._agent_thread_id()))
        return {
            "request_id": interrupt_request_id(base_request_id, interrupt_id) if interrupt_id else base_request_id,
            "kind": KIND_TOOL_APPROVAL,
            "prompt": prompt or (f"Approve tool call: {calls}" if calls else "Approve the agent's next action?"),
            "options": [{"action_id": d, "label": DECISION_LABELS.get(d, d.title())} for d in allowed],
            "allowed_decisions": allowed,
            "action_requests": action_requests,
        }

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
        from lfx.graph.checkpoint.request_ids import request_id_targets_vertex

        decisions = getattr(self.graph, "human_input_decisions", None)
        if not isinstance(decisions, dict):
            return False
        return any(request_id_targets_vertex(str(key), self._id, thread_id) for key in decisions)

    def _injected_agent_decision(self, thread_id: str, interrupt_id: str | None = None) -> dict[str, Any] | None:
        """Human decision for this agent's pending approval, injected on resume.

        Nonce-keyed decisions must match the pending interrupt exactly; the bare
        ``component:thread`` key is only honored for checkpoints written before the
        nonce existed, so an earlier approval's answer can never satisfy a later pause.

        Callers with no ``interrupt_id`` (saved flows freeze pre-nonce agent code)
        get the lone nonce-keyed decision for this thread — never a guess between
        several, so a stale answer still cannot satisfy a later pause.
        """
        from lfx.graph.checkpoint.request_ids import (
            interrupt_request_id,
            request_id_targets_vertex,
            vertex_request_id,
        )

        decisions = getattr(self.graph, "human_input_decisions", None)
        if not isinstance(decisions, dict):
            return None
        own = vertex_request_id(self._id, thread_id)
        if interrupt_id:
            return decisions.get(interrupt_request_id(own, interrupt_id))
        bare_match = decisions.get(own)
        if bare_match is not None:
            return bare_match
        nonced = [value for key, value in decisions.items() if request_id_targets_vertex(str(key), self._id, thread_id)]
        return nonced[0] if len(nonced) == 1 else None

    @staticmethod
    def _to_langgraph_decision(decision: dict[str, Any], action_request: dict[str, Any]) -> dict[str, Any]:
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

    async def _agent_stream_input(self, agent, config, input_dict):
        """Read the checkpoint before resuming; a stale response never restarts the model."""
        from langgraph.types import Command

        thread_id = self._agent_thread_id()
        if not thread_id:
            return input_dict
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
        resume = {"decisions": self._build_resume_decisions(decision, value.get("action_requests") or [])}
        actions = value.get("action_requests") or []
        if len(actions) == 1 and actions[0].get("tool_call_id"):
            resume["reviewed_action"] = actions[0]
        return Command(resume={interrupt_id: resume} if interrupt_id else resume)

    def _build_resume_decisions(
        self, decision: dict[str, Any], action_requests: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """One Decision per interrupted tool call (count must match), all from the human pick."""
        count = max(len(action_requests), 1)
        return [
            self._to_langgraph_decision(decision, action_requests[i] if i < len(action_requests) else {})
            for i in range(count)
        ]

    def _suspend_for_tool_approval(self, request: dict[str, Any], agent_message: Message) -> Message:
        """Request a graph pause carrying the tool-approval request, mirroring HumanInput.

        The actual suspend happens at the next ``check_and_handle_pause`` (start of the
        following ``build_vertices``); returning the partial message lets this vertex finish.
        """
        self.graph.request_pause(reason=HUMAN_INPUT_REQUIRED, data=request)
        # The graph's terminal event can mark the message complete before the
        # interrupt is inspected. Downstream artifact writers must see a partial run.
        agent_message.properties.state = "partial"
        self.status = "Awaiting human approval"
        return agent_message
