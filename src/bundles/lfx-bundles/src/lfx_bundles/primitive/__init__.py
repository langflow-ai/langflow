"""Primitive Systems background job components."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from lfx.utils.lazy_import import import_mod

if TYPE_CHECKING:
    from .primitive_run_status import PrimitiveRunStatusComponent
    from .primitive_submit_job import PrimitiveSubmitJobComponent

_dynamic_imports = {
    "PrimitiveRunStatusComponent": "primitive_run_status",
    "PrimitiveSubmitJobComponent": "primitive_submit_job",
}

__all__ = ["PrimitiveRunStatusComponent", "PrimitiveSubmitJobComponent"]


def __getattr__(name: str) -> Any:
    if name not in _dynamic_imports:
        msg = f"module '{__name__}' has no attribute '{name}'"
        raise AttributeError(msg)
    value = import_mod(name, _dynamic_imports[name], __name__)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return list(__all__)
