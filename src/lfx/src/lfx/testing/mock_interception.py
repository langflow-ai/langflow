"""Route unspecced mocks through a check against the third-party callable they replace.

``install`` wraps ``mock.patch``/``patch.object`` entry and ``MonkeyPatch.setattr``. Every unspecced
mock that replaces a third-party callable gets a checker; a call records a violation only while
``record_violations`` is active, so a mock created outside a guarded test is still checked inside one.
"""

# ruff: noqa: SLF001 - the guard hooks unittest.mock and MonkeyPatch internals by design.
from __future__ import annotations

import contextlib
import inspect
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypeGuard
from unittest import mock

import pytest

from lfx.testing.call_signatures import build_call_checker, is_third_party, resolve_patched_original

if TYPE_CHECKING:
    from collections.abc import Generator

_SKIPPED_FRAME_FILES = frozenset({mock.__file__, __file__})


@dataclass(frozen=True)
class MockCallViolation:
    """A call to an unspecced mock that the real callable would reject or drop."""

    target: str
    problem: str
    call_site: str

    def __str__(self) -> str:
        return f"{self.target} called at {self.call_site}: {self.problem}"


# One list per test being recorded; process-global because mock.patch itself is.
_recorders: list[list[MockCallViolation]] = []
_original_patch_enter = mock._patch.__enter__
_original_monkeypatch_setattr = pytest.MonkeyPatch.setattr


@contextlib.contextmanager
def record_violations() -> Generator[list[MockCallViolation]]:
    """Collect calls inside this block that the real callable rejects."""
    recorded: list[MockCallViolation] = []
    _recorders.append(recorded)
    try:
        yield recorded
    finally:
        # Identity, not list.remove: nested empty recorders compare equal.
        _recorders[:] = [r for r in _recorders if r is not recorded]


def take_recorded_violations() -> list[MockCallViolation]:
    """Return and clear the violations recorded by the innermost active block."""
    if not _recorders:
        return []
    taken = list(_recorders[-1])
    _recorders[-1].clear()
    return taken


def _owner_name(owner: object) -> str:
    if inspect.ismodule(owner):
        return owner.__name__
    klass = owner if inspect.isclass(owner) else type(owner)
    return f"{klass.__module__}.{klass.__qualname__}"


def _call_site() -> str:
    frame = sys._getframe(1)
    while frame is not None and frame.f_code.co_filename in _SKIPPED_FRAME_FILES:
        frame = frame.f_back
    return "<unknown>" if frame is None else f"{frame.f_code.co_filename}:{frame.f_lineno}"


def _is_unspecced_mock(value: object) -> TypeGuard[mock.Mock]:
    return isinstance(value, mock.Mock) and value._spec_class is None and value._spec_signature is None


def _guard(owner: object, name: str, own_value: object) -> None:
    """Make calls to the mock now at ``owner.name`` check the callable it replaced."""
    replacement = getattr(owner, name, None)
    if not _is_unspecced_mock(replacement):
        return
    original, drop_first = resolve_patched_original(owner, name, own_value)
    if not callable(original) or isinstance(original, mock.NonCallableMock) or not is_third_party(original):
        return
    checker = build_call_checker(original, drop_first=drop_first)
    if checker is None:
        return
    target = f"{_owner_name(owner)}.{name}"

    def check_call(_mock: object, /, *args: Any, **kwargs: Any) -> None:
        # Outside a guarded test nothing records, so skip the check itself.
        if not _recorders:
            return
        problem = checker(args, kwargs)
        if problem:
            _recorders[-1].append(MockCallViolation(target, problem, _call_site()))

    # Every Mock instance has its own subclass, so this only affects ``replacement``.
    type(replacement)._mock_check_sig = check_call


def _guarded_patch_enter(self: Any) -> Any:
    result = _original_patch_enter(self)
    if self.temp_original is not mock.DEFAULT:
        owner = self.target
        own_value = self.temp_original if self.is_local or not inspect.isclass(owner) else None
        _guard(owner, self.attribute, own_value)
    return result


def _guarded_monkeypatch_setattr(self: pytest.MonkeyPatch, *args: Any, **kwargs: Any) -> None:
    _original_monkeypatch_setattr(self, *args, **kwargs)
    owner, name, old_value = self._setattr[-1]
    # pytest stores a class attribute's raw __dict__ entry (a classmethod is not callable) and its
    # NOTSET sentinel when the class only inherits the name; the resolver handles both from None.
    is_descriptor = isinstance(old_value, (classmethod, staticmethod))
    _guard(owner, name, old_value if is_descriptor or callable(old_value) else None)


def install() -> None:
    """Route ``mock.patch`` and ``monkeypatch.setattr`` through the guard (idempotent)."""
    mock._patch.__enter__ = _guarded_patch_enter
    pytest.MonkeyPatch.setattr = _guarded_monkeypatch_setattr


def uninstall() -> None:
    mock._patch.__enter__ = _original_patch_enter
    pytest.MonkeyPatch.setattr = _original_monkeypatch_setattr
