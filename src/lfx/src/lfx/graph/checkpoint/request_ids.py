"""Request ids: how a resume decision finds the vertex that paused.

A vertex pauses under ``vertex_id:run_id``. An Agent appends the interrupt id of each approval, and a
vertex that runs a nested flow appends ``nested:`` and the child's own request id. A While Loop carries
its iteration's pause the same way, with the iteration's number after ``nested:``
(``vertex_id:run_id:nested:{iteration}:`` and the child's id).
"""

from __future__ import annotations


def vertex_request_id(vertex_id: str, run_id: str) -> str:
    """``vertex_id:run_id``, the request id of a vertex's own pause."""
    return f"{vertex_id}:{run_id}"


def interrupt_request_id(base: str, interrupt_id: str) -> str:
    """``base:interrupt_id``, the request id of one Agent approval, where ``base`` is the Agent's own request id."""
    return f"{base}:{interrupt_id}"


def request_id_targets_vertex(request_id: str, vertex_id: str, run_id: str) -> bool:
    """Whether a resume ``request_id`` addresses this vertex's pause.

    Node pauses use ``vertex_id:run_id``; agent tool-approval pauses append a
    per-pause interrupt id (``vertex_id:run_id:interrupt_id``) so each approval
    in one run is individually addressable and a stale resume for an earlier
    approval cannot be applied to a later one.
    """
    base = vertex_request_id(vertex_id, run_id)
    return request_id == base or request_id.startswith(base + ":")


def nested_request_prefix(vertex_id: str, run_id: str) -> str:
    """``vertex_id:run_id:nested:``, the prefix of the request ids a nested run under this vertex pauses with.

    The child's own request id follows it, so the id still targets the vertex that runs the child. It is
    also the child's slot in the parent's ``child_checkpoints``.
    """
    return f"{vertex_request_id(vertex_id, run_id)}:nested:"
