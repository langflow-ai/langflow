"""Headless Langflow Assistant runner for MCP clients.

External MCP clients have no frontend to apply ``flow_update`` SSE
events, so any canvas change the assistant produces must be persisted
server-side before returning. The runner drives the SAME streaming
pipeline the UI uses — the non-streaming path skips intent
classification and the agent chats instead of building.
"""

from __future__ import annotations

import copy
import json
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from fastapi import HTTPException
from lfx.log.logger import logger
from lfx.mcp.flow_builder_tools import get_working_flow

from langflow.agentic.api.deps import enforce_agentic_component_admin
from langflow.agentic.api.router import _resolve_assistant_context
from langflow.agentic.api.schemas import AssistantRequest
from langflow.agentic.services.assistant_service import execute_flow_with_validation_streaming
from langflow.agentic.services.flow_types import LANGFLOW_ASSISTANT_FLOW
from langflow.api.utils.core import release_db_transaction
from langflow.api.v1.flow_conflict import claim_version_token
from langflow.api.v1.flows import _new_flow, _save_flow_to_fs, _validate_catalog_policy_for_write
from langflow.initial_setup.setup import get_or_create_default_folder
from langflow.services.database.models.flow.guards import ensure_flow_unlocked, lock_flow_for_update
from langflow.services.database.models.flow.model import Flow, FlowCreate
from langflow.services.database.models.user.model import User
from langflow.services.deps import get_catalog_policy_service, get_storage_service
from langflow.services.model_provider_policy_scope import scoped_model_provider_policy_for_flow

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from sqlmodel.ext.asyncio.session import AsyncSession

    ProgressCallback = Callable[[dict[str, Any]], Awaitable[None]]

DEFAULT_FLOW_NAME = "Assistant Flow"


async def _discard_provisional_flow(session: AsyncSession, flow: Flow) -> None:
    """Best-effort removal of a flow this run created; never masks the run's own error."""
    # Read the id first: rollback expires the instance, and touching an expired
    # attribute on an AsyncSession triggers sync IO (greenlet_spawn error).
    flow_id = flow.id
    try:
        await session.rollback()
        row = await session.get(Flow, flow_id)
        if row is not None:
            await session.delete(row)
            await session.commit()
    except Exception:  # noqa: BLE001
        logger.warning("assistant.provisional_flow.discard_failed flow_id=%s", flow_id, exc_info=True)


async def _ensure_flow(session: AsyncSession, user_id: UUID, flow_id: str | None) -> tuple[Flow, bool]:
    if flow_id:
        try:
            flow_uuid = UUID(flow_id)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Invalid flow_id: not a valid UUID.") from exc
        flow = await session.get(Flow, flow_uuid)
        if flow is None or (flow.user_id is not None and str(flow.user_id) != str(user_id)):
            raise HTTPException(status_code=404, detail="Flow not found.")
        return flow, False

    folder = await get_or_create_default_folder(session, user_id)
    new_flow = FlowCreate(
        name=DEFAULT_FLOW_NAME,
        description="Created by the Langflow Assistant via MCP",
        data={"nodes": [], "edges": []},
        folder_id=folder.id,
        user_id=user_id,
    )
    storage_service = get_storage_service()
    created = await _new_flow(session=session, flow=new_flow, user_id=user_id, storage_service=storage_service)
    await session.commit()
    # _new_flow returns a FlowRead; re-fetch the ORM row so later edits persist.
    db_flow = await session.get(Flow, created.id)
    if db_flow is None:
        raise HTTPException(status_code=500, detail="Flow creation failed.")
    return db_flow, True


class _CanvasState:
    """Fallback event replay for headless runs when no working-flow snapshot exists.

    Handles ``set_flow`` / ``add_component`` / ``connect``. The authoritative
    source is the server-side working flow (it captures configure/remove/
    tool-mode/select-output too); this replay only runs when that snapshot is
    unavailable. ``changed`` flips on ANY ``flow_update`` so persistence is
    gated on "the agent mutated the canvas", not on the subset replayed here.
    """

    def __init__(self, initial_data: dict[str, Any] | None) -> None:
        self.data: dict[str, Any] = copy.deepcopy(initial_data) if initial_data else {}
        self.data.setdefault("nodes", [])
        self.data.setdefault("edges", [])
        self.name: str | None = None
        self.changed = False

    def apply(self, event: dict[str, Any]) -> None:
        # Any flow_update is a canvas mutation, including actions only the
        # authoritative working-flow snapshot captures (configure/remove/etc.).
        self.changed = True
        action = event.get("action")
        if action == "set_flow":
            payload = event.get("flow")
            if isinstance(payload, dict) and payload.get("data"):
                self.data = payload["data"]
                self.name = payload.get("name") or self.name
                self.changed = True
        elif action == "add_component" and isinstance(event.get("node"), dict):
            node = event["node"]
            self.data["nodes"] = [n for n in self.data["nodes"] if n.get("id") != node.get("id")]
            self.data["nodes"].append(node)
            self.changed = True
        elif action == "connect" and isinstance(event.get("edge"), dict):
            edge = event["edge"]
            self.data["edges"] = [e for e in self.data["edges"] if e.get("id") != edge.get("id")]
            self.data["edges"].append(edge)
            self.changed = True


def _apply_field_edit(flow_data: dict[str, Any], edit: dict[str, Any]) -> None:
    """Write a proposed field value into the working flow, by component id + field.

    Resolves the node by id (index-independent — nodes may have shifted since
    the proposal was emitted) and sets its template field value. No-op when the
    node or field cannot be resolved (e.g. the node was removed this turn).
    """
    component_id = edit.get("component_id")
    field = edit.get("field")
    if not component_id or not field:
        return
    for node in flow_data.get("nodes", []):
        nid = node.get("data", {}).get("id", node.get("id"))
        if nid != component_id:
            continue
        template = node.get("data", {}).get("node", {}).get("template", {})
        target = template.get(field)
        if isinstance(target, dict):
            target["value"] = edit.get("new_value")
        return


async def _consume_stream(
    stream, initial_data: dict[str, Any] | None, on_progress: ProgressCallback | None = None
) -> tuple[_CanvasState, dict[str, Any] | None, str | None, str | None, list[dict[str, Any]]]:
    """Drain the SSE stream into (canvas_state, working_snapshot, result_text, error_text, field_edits).

    ``working_snapshot`` is captured at the ``complete`` event, where the
    working flow is still alive — the generator's ``finally`` only resets it
    after iteration ends. ``field_edits`` are the ``edit_field`` proposals the
    working flow never applied; the caller writes them in before persisting.
    """
    canvas = _CanvasState(initial_data)
    working_snapshot: dict[str, Any] | None = None
    result_text: str | None = None
    error_text: str | None = None
    field_edits: list[dict[str, Any]] = []
    async for chunk in stream:
        for line in str(chunk).splitlines():
            if not line.startswith("data: "):
                continue
            try:
                event = json.loads(line[len("data: ") :])
            except json.JSONDecodeError:
                continue
            event_type = event.get("event")
            if event_type == "progress" and on_progress is not None:
                # Forwarding is best-effort: a broken notification channel must
                # never abort the assistant run itself.
                try:
                    await on_progress(event)
                except Exception as exc:  # noqa: BLE001
                    logger.debug(f"Assistant progress forwarding failed; continuing the run: {exc}")
            elif event_type == "flow_update":
                canvas.apply(event)
                if event.get("action") == "edit_field":
                    field_edits.append(event)
            elif event_type == "complete":
                data = event.get("data") or {}
                result_text = data.get("result")
                working = get_working_flow()
                working_data = working.get("data") if isinstance(working, dict) else None
                if isinstance(working_data, dict) and isinstance(working_data.get("nodes"), list):
                    working_snapshot = copy.deepcopy(working)
            elif event_type == "error":
                error_text = event.get("message")
    return canvas, working_snapshot, result_text, error_text, field_edits


async def run_assistant_and_persist(
    *,
    session: AsyncSession,
    user_id: UUID,
    instruction: str,
    flow_id: str | None = None,
    provider: str | None = None,
    model_name: str | None = None,
    session_id: str | None = None,
    on_progress: ProgressCallback | None = None,
) -> dict[str, Any]:
    """Run the assistant against a flow and persist any canvas changes.

    ``on_progress`` (optional) is awaited with each raw ``progress`` SSE event
    so callers (e.g. the MCP tool) can stream step updates; failures there are
    swallowed so they never break the run. Returns a dict with: ``flow_id``,
    ``link``, ``result`` (assistant reply text), ``flow_changed``,
    ``session_id``, ``provider`` and ``model_name``.
    """
    # The legacy standalone MCP server calls this runner directly, without the
    # HTTP assistant route's caller-aware dependency. Check before _ensure_flow
    # creates a row or the assistant loads any provider credentials.
    acting_user = await session.get(User, user_id)
    is_superuser = bool(getattr(acting_user, "is_superuser", False))
    enforce_agentic_component_admin(is_superuser=is_superuser)

    flow, created_new = await _ensure_flow(session, user_id, flow_id)
    reviewed_version_token = None if created_new else flow.version_token
    if not created_new:
        # Fail before invoking the model. Locked flows are read-only to the
        # headless assistant just as they are to direct MCP edit tools.
        ensure_flow_unlocked(flow)

    request = AssistantRequest(
        flow_id=str(flow.id),
        input_value=instruction,
        provider=provider,
        model_name=model_name,
        session_id=session_id,
        max_retries=None,
    )
    # raw_cause on SSE error details is superuser-only; use the authenticated
    # actor's DB role read above before the long-running stream releases this transaction.
    try:
        with scoped_model_provider_policy_for_flow(
            flow,
            user_id=user_id,
            is_superuser=is_superuser,
        ):
            # Resolve provider authorization before credential reads, then retain
            # the same trusted scope while the Assistant builds and verifies the
            # working graph.
            ctx = await _resolve_assistant_context(request, user_id, session)

            # The agent loop below can run for minutes; end the read transaction now
            # so it doesn't pin a pooled connection (Postgres: idle-in-transaction)
            # for the whole run (#14445). Persistence re-reads under a fresh short
            # transaction (the FOR UPDATE below), so the lock ordering is preserved.
            await release_db_transaction(session)

            stream = execute_flow_with_validation_streaming(
                flow_filename=LANGFLOW_ASSISTANT_FLOW,
                input_value=instruction,
                global_variables=ctx.global_vars,
                max_retries=ctx.max_retries,
                user_id=str(user_id),
                session_id=ctx.session_id,
                provider=ctx.provider,
                model_name=ctx.model_name,
                api_key_var=ctx.api_key_name,
                apply_edits_immediately=True,
                is_superuser=is_superuser,
            )
            canvas, working_snapshot, result_text, error_text, field_edits = await _consume_stream(
                stream, flow.data, on_progress
            )
    except BaseException:
        if created_new:
            # The run failed (no model provider, cancelled, crashed) before it
            # could build anything: don't leave the provisional flow behind.
            await _discard_provisional_flow(session, flow)
        raise

    if canvas.changed:
        if not created_new:
            # The assistant can run for a while. Re-read under a row lock so a
            # concurrent lock toggle and this write are ordered atomically.
            await lock_flow_for_update(session, flow)
            ensure_flow_unlocked(flow)
            # Take the writer's turn against the version this run started from.
            # A run can take minutes, and without this the assistant wrote over
            # whatever a person saved in the meantime and told nobody -- measured:
            # a human saved, the run finished, and the human's edit was simply
            # gone. Refusing instead turns silent loss into something the caller
            # can see and re-run.
            claimed = await claim_version_token(session, flow, reviewed_version_token)
        flow_data = working_snapshot["data"] if working_snapshot else canvas.data
        # Headless MCP has no UI to apply an edit_field review proposal, so apply
        # each to the working flow here or the text edit is dropped (Bug #13641).
        for edit in field_edits:
            _apply_field_edit(flow_data, edit)
        try:
            _validate_catalog_policy_for_write(
                flow_data,
                snapshot=get_catalog_policy_service().snapshot,
            )
        except HTTPException:
            if created_new:
                # The assistant needs a committed flow id while it runs. Do not
                # leave that provisional row behind when its generated graph is
                # rejected before the caller ever receives the id or link.
                await session.delete(flow)
                await session.commit()
            raise
        flow.data = flow_data
        flow.updated_at = datetime.now(timezone.utc)
        # Take the writer's turn like any other graph write. Persisting without
        # rotating leaves every open editor holding a token that still matches,
        # so their next save silently overwrites what the assistant just wrote
        # and no one is told -- the lost update the token exists to prevent.
        # ``claimed`` is None for a flow this run created, or a legacy row with no
        # token to compare; either way a fresh one is what the editors need.
        flow.version_token = claimed if not created_new and claimed else uuid4()
        flow.last_modified_by = user_id
        if created_new and canvas.name:
            flow.name = canvas.name
        session.add(flow)
        await session.commit()
        await _save_flow_to_fs(flow, user_id, get_storage_service())
    elif created_new:
        # A run that only answered (listed flows, scheduled a run, explained
        # something) built nothing on the provisional canvas. Leaving it would
        # litter the project with an empty "Untitled" flow per question.
        await session.delete(flow)
        await session.commit()
        return {
            "flow_id": None,
            "link": None,
            "result": result_text or error_text,
            "error": error_text,
            "flow_changed": False,
            "session_id": ctx.session_id,
            "provider": ctx.provider,
            "model_name": ctx.model_name,
        }

    return {
        "flow_id": str(flow.id),
        "link": f"/flow/{flow.id}",
        "result": result_text or error_text,
        "error": error_text,
        "flow_changed": canvas.changed,
        "session_id": ctx.session_id,
        "provider": ctx.provider,
        "model_name": ctx.model_name,
    }
