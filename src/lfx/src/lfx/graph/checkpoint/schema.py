"""Durable checkpoint data model for HITL graph suspend/resume (LE-1440).

Every field must survive a JSON round-trip (the durable store persists
checkpoints as JSON), including the set-typed execution-state fields.
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from importlib import import_module
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field

from lfx.log.logger import logger

_WIRE_KIND = "__lfx_ser__"


def _has_nonfinite_float(value: Any) -> bool:
    """Inspect model fields before JSON serializers can silently replace them."""
    if isinstance(value, float):
        return not math.isfinite(value)
    if isinstance(value, BaseModel):
        value = dict(value)
    if isinstance(value, dict):
        return any(_has_nonfinite_float(item) for item in value.values())
    if isinstance(value, (list, tuple, set, frozenset)):
        return any(_has_nonfinite_float(item) for item in value)
    return False


class VertexCheckpointData(BaseModel):
    vertex_id: str
    built: bool = False
    state: str = "ACTIVE"
    results: dict[str, Any] = Field(default_factory=dict)
    artifacts: dict[str, Any] = Field(default_factory=dict)
    built_object: Any = None
    built_result: Any = None


class GraphCheckpoint(BaseModel):
    checkpoint_id: str = Field(default_factory=lambda: uuid4().hex)
    run_id: str
    flow_id: str | None = None
    # Server-set storage provenance for public flows whose execution uses a virtual flow_id.
    source_flow_id: str | None = None
    session_id: str | None = None
    # The identity the run started under; restored so a resumed run continues as the same
    # user (e.g. self.user_id-reading components keep working after a HITL pause).
    user_id: str | None = None
    # Runner-owned provenance, separate from the user-supplied flow payload.
    headless_filesystem_user_id: str | None = None
    job_id: str | None = None
    flow_payload: dict[str, Any] = Field(default_factory=dict)
    run_map: dict[str, list[str]] = Field(default_factory=dict)
    run_predecessors: dict[str, list[str]] = Field(default_factory=dict)
    vertices_to_run: set[str] = Field(default_factory=set)
    vertices_being_run: set[str] = Field(default_factory=set)
    ran_at_least_once: set[str] = Field(default_factory=set)
    run_queue: list[str] = Field(default_factory=list)
    call_order: list[str] = Field(default_factory=list)
    vertices_layers: list[list[str]] = Field(default_factory=list)
    first_layer: list[str] = Field(default_factory=list)
    inactivated_vertices: set[str] = Field(default_factory=set)
    branch_inactivation_sources: dict[str, set[str]] = Field(default_factory=dict)
    conditionally_excluded_vertices: set[str] = Field(default_factory=set)
    activated_vertices: list[str] = Field(default_factory=list)
    vertex_results: dict[str, VertexCheckpointData] = Field(default_factory=dict)
    pause_context: dict[str, Any] | None = None
    human_input_decisions: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    expires_at: datetime | None = None


def serialize_value(value: Any) -> dict[str, Any] | None:
    """Encode a built value into a JSON-safe tagged envelope.

    Opaque objects (no faithful JSON form) degrade to None rather than raising:
    a checkpoint must still be writable when one vertex holds e.g. a client
    handle, and resume re-derives such objects from the rebuilt component.

    A model is only encoded when its JSON dump validates back into the same model, because a
    dump that succeeds but cannot be re-validated would poison the checkpoint and fail every
    later resume instead of failing here.

    Limitation: paused vertex state that is not JSON-serializable is NOT restored
    on resume (it returns as None). A flow that depends on such state downstream of
    the pause must re-derive it from the rebuilt node, not from the checkpoint.
    """
    # The durable JSON writer turns non-finite floats into null. Mark them as
    # opaque so resume recomputes the producer instead of trusting corrupted state.
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if value is None or isinstance(value, (str, int, float, bool)):
        return {_WIRE_KIND: "raw", "value": value}
    if isinstance(value, BaseModel):
        module = type(value).__module__
        # Why: _restore_model only imports lfx.* modules (importing arbitrary modules from stored
        # data is injection). A non-lfx model would checkpoint fine but raise TypeError on every
        # resume — leaving the run permanently stuck — so degrade it to None here for symmetry.
        if not module.startswith("lfx."):
            logger.debug("checkpoint: dropping non-lfx model %s", type(value).__qualname__)
            return None
        try:
            if _has_nonfinite_float(value):
                return None
            dumped = value.model_dump(mode="json")
            # mode="json" can still leave NaN/Infinity inside a model payload.
            # Validation alone accepts those values before the store changes them.
            json.dumps(dumped, allow_nan=False)
        except Exception:  # noqa: BLE001
            # Opaque field (LLM client / model class) can't round-trip; degrade to None.
            logger.debug("checkpoint: dropping non-serializable model %s", type(value).__qualname__)
            return None
        # Why: a successful dump is NOT proof the value round-trips. Pydantic can degrade a field it
        # cannot represent in JSON to its repr *without warning* -- langchain-core >= 1.6.1 does this
        # for BaseTool.func/coroutine, so an agent's tool dumped to "<function ... at 0x...>" and then
        # failed validation on every resume ("Input should be callable"), stranding the paused run.
        # Validating here keeps the drop symmetric with _restore_model: anything that would raise on
        # resume is dropped at write time instead, and the rebuilt component re-derives it.
        try:
            type(value).model_validate(dumped)
        except Exception:  # noqa: BLE001
            logger.debug("checkpoint: dropping model %s whose dump does not round-trip", type(value).__qualname__)
            return None
        return {
            _WIRE_KIND: "model",
            "module": module,
            "name": type(value).__qualname__,
            "value": dumped,
        }
    if isinstance(value, dict):
        if not all(isinstance(k, str) for k in value):
            return None
        return {_WIRE_KIND: "dict", "value": {k: serialize_value(v) for k, v in value.items()}}
    if isinstance(value, (list, tuple)):
        return {_WIRE_KIND: "list", "value": [serialize_value(v) for v in value]}
    return None


def wire_has_opaque_drop(wire: Any) -> bool:
    """True if serialization dropped an opaque member somewhere in the envelope tree.

    serialize_value encodes a genuine None as a "raw" envelope but returns a bare None when it
    drops an opaque value (e.g. a DataFrame member of a dict). A bare None anywhere therefore means
    the value could not be checkpointed faithfully — the caller must not persist it as built state.
    """
    if wire is None:
        return True
    if not isinstance(wire, dict):
        return False
    kind = wire.get(_WIRE_KIND)
    payload = wire.get("value")
    if kind == "dict":
        return any(wire_has_opaque_drop(v) for v in (payload or {}).values())
    if kind == "list":
        return any(wire_has_opaque_drop(v) for v in (payload or []))
    return False


def deserialize_value(wire: dict[str, Any] | None) -> Any:
    if wire is None:
        return None
    kind = wire.get(_WIRE_KIND)
    payload = wire.get("value")
    if kind == "raw":
        return payload
    if kind == "dict":
        return {k: deserialize_value(v) for k, v in (payload or {}).items()}
    if kind == "list":
        return [deserialize_value(v) for v in (payload or [])]
    if kind == "model":
        return _restore_model(wire["module"], wire["name"], payload)
    msg = f"Unknown checkpoint wire kind: {kind!r}"
    raise TypeError(msg)


def _restore_model(module_name: str, class_name: str, payload: Any) -> Any:
    # Why: the module path is data read back from storage — importing arbitrary modules from it would be injection.
    if not module_name.startswith("lfx."):
        msg = f"Refusing to restore checkpoint model from non-lfx module {module_name!r}"
        raise TypeError(msg)
    obj: Any = import_module(module_name)
    for part in class_name.split("."):
        obj = getattr(obj, part)
    if not (isinstance(obj, type) and issubclass(obj, BaseModel)):
        msg = f"{module_name}.{class_name} is not a pydantic model"
        raise TypeError(msg)
    return obj.model_validate(payload)
