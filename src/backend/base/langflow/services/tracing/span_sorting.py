"""Span pre-insertion utilities for the native tracer.

Provides UUID resolution and topological sorting so that parent spans are
always inserted before their children — a requirement for PostgreSQL's
immediate foreign-key enforcement on ``span.parent_span_id → span.id``.
Also leaves out the messages that a step of an agent repeats from the step before it.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid5

from lfx.log.logger import logger

from langflow.services.database.models.traces.model import SpanType

# Deterministic namespace for generating span UUIDs from non-UUID string IDs.
LANGFLOW_SPAN_NAMESPACE = UUID("a3e1c2d4-5b6f-7890-abcd-ef1234567890")


def resolve_span_uuid(span_id: str | UUID, trace_id: UUID) -> UUID:
    if isinstance(span_id, UUID):
        return span_id
    try:
        return UUID(span_id)
    except (ValueError, TypeError):
        return uuid5(LANGFLOW_SPAN_NAMESPACE, f"{trace_id}-{span_id}")


def resolve_span_uuids(
    completed_spans: list[dict[str, Any]],
    trace_id: UUID,
) -> list[tuple[dict[str, Any], UUID, UUID | None]]:
    """Pre-compute DB UUIDs for each span and its parent.

    Returns a list of (span_data, span_uuid, parent_uuid) tuples that can
    be topologically sorted before insertion.

    Args:
        completed_spans: List of completed span dicts.
        trace_id: The trace UUID used as part of the deterministic namespace
            when generating UUIDs from non-UUID string IDs.
    """
    resolved: list[tuple[dict[str, Any], UUID, UUID | None]] = []
    for span_data in completed_spans:
        span_uuid = resolve_span_uuid(span_data["id"], trace_id)
        parent_id = span_data.get("parent_span_id")
        parent_uuid = resolve_span_uuid(parent_id, trace_id) if parent_id else None
        resolved.append((span_data, span_uuid, parent_uuid))
    return resolved


def topological_sort_spans(
    resolved: list[tuple[dict[str, Any], UUID, UUID | None]],
) -> list[tuple[dict[str, Any], UUID, UUID | None]]:
    """Sort spans so parents appear before children.

    PostgreSQL enforces foreign-key constraints at INSERT time, so a child
    span referencing ``parent_span_id`` will fail if the parent row hasn't
    been written yet.  This performs a Kahn's-algorithm-style topological
    sort over the batch so that every parent is inserted first.

    Spans whose ``parent_span_id`` points outside the current batch are
    detached from that missing parent. Native tracing persists a trace's
    spans in a single batch, so retaining the reference would violate the
    immediate foreign-key constraint.
    """
    batch_ids = {span_uuid for _, span_uuid, _ in resolved}

    normalized: list[tuple[dict[str, Any], UUID, UUID | None]] = []
    missing_parent_count = 0
    for span_data, span_uuid, parent_uuid in resolved:
        normalized_parent_uuid = parent_uuid
        if normalized_parent_uuid is not None and normalized_parent_uuid not in batch_ids:
            normalized_parent_uuid = None
            missing_parent_count += 1
        normalized.append((span_data, span_uuid, normalized_parent_uuid))

    if missing_parent_count:
        logger.warning(
            "Detached %d tracing spans from missing parents to preserve database integrity.",
            missing_parent_count,
        )

    sorted_spans: list[tuple[dict[str, Any], UUID, UUID | None]] = []
    inserted: set[UUID] = set()
    remaining = normalized

    while remaining:
        next_round: list[tuple[dict[str, Any], UUID, UUID | None]] = []
        progress = False
        for item in remaining:
            _, span_uuid, parent_uuid = item
            if parent_uuid is None or parent_uuid in inserted:
                sorted_spans.append(item)
                inserted.add(span_uuid)
                progress = True
            else:
                next_round.append(item)

        if not progress:
            # Cycle or unresolvable dependency detected.
            # To avoid reintroducing foreign-key violations, break the cycle by
            # nulling out parent_span_id for the remaining spans before inserting.
            if next_round:
                logger.warning(
                    "Detected cycle or unresolvable span dependencies in tracing batch; "
                    "breaking parent relationships for %d spans to preserve DB integrity.",
                    len(next_round),
                )
            for span_data, span_uuid, _parent_uuid in next_round:
                # Append with a nulled parent — do NOT mutate the original span_data
                # dict because callers may still reference it after the sort.
                sorted_spans.append((span_data, span_uuid, None))
            break
        remaining = next_round

    return sorted_spans


def leave_out_repeated_messages(
    resolved: list[tuple[dict[str, Any], UUID, UUID | None]],
) -> list[tuple[dict[str, Any], UUID, UUID | None]]:
    """Leave out the messages that a step of an agent repeats from the step before it.

    LangChain runs an agent as a graph, which has one span and a child span for each step. Most steps get the whole
    conversation as input, and the agent's log has that input once more. If a step's messages start with all the
    messages of the step before it in the same graph, the step keeps only the ones after them, and
    ``messages_in_earlier_steps`` says how many it left out. A step that already has a key with this name is saved
    whole. Steps that started at the same time are moved one microsecond apart.
    """
    langchain_ids = {span_uuid for span, span_uuid, _ in resolved if span.get("span_source") == "langchain"}
    last_messages: dict[UUID | tuple[UUID, str], list[str]] = {}

    def shorten(inputs: Any, graph: UUID | tuple[UUID, str]) -> Any:
        match inputs:
            case {"messages": list(messages)}:
                # Compare the JSON that is saved, because 1 == True in Python.
                saved = [json.dumps(message) for message in messages]
                earlier = last_messages.get(graph)
                last_messages[graph] = saved
                if earlier and saved[: len(earlier)] == earlier and "messages_in_earlier_steps" not in inputs:
                    return {"messages_in_earlier_steps": len(earlier), **inputs, "messages": messages[len(earlier) :]}
        return inputs

    def shorten_log(entry: Any, component: UUID) -> Any:
        match entry:
            case {"message": {"type": "chain_start", "parent_run_id": str(graph), "inputs": inputs} as message}:
                return {**entry, "message": {**message, "inputs": shorten(inputs, (component, graph))}}
        return entry

    # Shorten copies, because the tracer still holds the original spans.
    rows = [(dict(span), span_uuid, parent_uuid) for span, span_uuid, parent_uuid in resolved]
    last_start = datetime.min.replace(tzinfo=timezone.utc)
    for span, span_uuid, parent_uuid in sorted(rows, key=lambda row: row[0]["start_time"]):
        if span["span_type"] == SpanType.CHAIN and parent_uuid is not None and parent_uuid in langchain_ids:
            # A reader finds the step before by its start time, so no two steps may have the same one.
            span["start_time"] = last_start = max(span["start_time"], last_start + timedelta(microseconds=1))
            span["end_time"] = max(span["end_time"], last_start)
            span["inputs"] = shorten(span["inputs"], parent_uuid)
        match span["outputs"]:
            case {"logs": list(logs)}:
                span["outputs"] = {**span["outputs"], "logs": [shorten_log(entry, span_uuid) for entry in logs]}
    return rows
