"""Strict-mock guard: fail component tests whose mocks accept calls the real library would not.

A plain ``MagicMock`` accepts any arguments, so a test that mocks a third-party class keeps
passing after the library renames a parameter (Cassandra Graph's ``node_table`` ->
``table_name``, #16210). This pytest plugin finds mocks installed without ``spec``/``autospec``
through ``mock.patch``, ``patch.object`` or ``monkeypatch.setattr`` in place of a third-party
callable, and checks every call to them against the real callable. For pydantic models it
also flags kwargs that are neither fields nor aliases, which the model would silently drop.

Enable it with ``-p lfx.testing.strict_mocks``. It only engages for tests under
``tests/unit/components/`` and ``bundles/<name>/tests/``.
"""

# ruff: noqa: SLF001 - the guard hooks unittest.mock and MonkeyPatch internals by design.
from __future__ import annotations

import contextlib
import inspect
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from unittest import mock

import pytest

from lfx.testing.call_signatures import build_call_checker, is_third_party, resolve_patched_original

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

_GUARDED_DIR_PARTS = ("tests", "unit", "components")
_BUNDLES_DIR = "bundles"
_TESTS_DIR = "tests"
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


def is_guarded_test(path: Path) -> bool:
    """Return True for component tests (backend, lfx) and bundle tests."""
    parts = path.parts
    for i in range(len(parts) - 2):
        if parts[i : i + 3] == _GUARDED_DIR_PARTS:
            return True
        if parts[i] == _BUNDLES_DIR and parts[i + 2] == _TESTS_DIR:
            return True
    return False


@contextlib.contextmanager
def record_violations() -> Iterator[list[MockCallViolation]]:
    """Check mocks installed inside this block and collect the calls the real callable rejects."""
    recorded: list[MockCallViolation] = []
    _recorders.append(recorded)
    try:
        yield recorded
    finally:
        # Identity, not list.remove: nested empty recorders compare equal.
        _recorders[:] = [r for r in _recorders if r is not recorded]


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


def _is_unspecced_mock(value: object) -> bool:
    return isinstance(value, mock.CallableMixin) and value._spec_class is None and value._spec_signature is None


def _guard(owner: object, name: str, own_value: object) -> None:
    """Make calls to the mock now at ``owner.name`` check the callable it replaced."""
    replacement = getattr(owner, name, None)
    if not _recorders or not _is_unspecced_mock(replacement):
        return
    original, drop_first = resolve_patched_original(owner, name, own_value)
    if not callable(original) or isinstance(original, mock.NonCallableMock) or not is_third_party(original):
        return
    checker = build_call_checker(original, drop_first=drop_first)
    if checker is None:
        return
    target = f"{_owner_name(owner)}.{name}"

    def check_call(_mock: object, /, *args: Any, **kwargs: Any) -> None:
        problem = checker(args, kwargs)
        if problem and _recorders:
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
    # pytest records a missing class-level original as its NOTSET sentinel, which is not callable.
    _guard(owner, name, old_value if callable(old_value) else None)


def install() -> None:
    """Route ``mock.patch`` and ``monkeypatch.setattr`` through the guard (idempotent)."""
    mock._patch.__enter__ = _guarded_patch_enter
    pytest.MonkeyPatch.setattr = _guarded_monkeypatch_setattr


def uninstall() -> None:
    mock._patch.__enter__ = _original_patch_enter
    pytest.MonkeyPatch.setattr = _original_monkeypatch_setattr


def pytest_configure(config: pytest.Config) -> None:  # noqa: ARG001
    install()


def pytest_unconfigure(config: pytest.Config) -> None:  # noqa: ARG001
    uninstall()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_protocol(item: pytest.Item, nextitem: pytest.Item | None) -> Any:  # noqa: ARG001
    if not is_guarded_test(item.path):
        return (yield)
    with record_violations():
        return (yield)


def _fail_on_recorded_violations() -> None:
    """Fail the current phase for violations recorded since the last check, reporting each once."""
    if not _recorders or not _recorders[-1]:
        return
    details = "\n".join(f"  - {violation}" for violation in _recorders[-1])
    _recorders[-1].clear()
    pytest.fail(
        "Strict-mock guard: a mock without spec/autospec was called with arguments the real "
        f"callable does not accept.\n{details}\n"
        "Mock third-party classes with autospec=True / create_autospec, or use the real class "
        "and stub only network/I/O.",
        pytrace=False,
    )


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item: pytest.Item) -> Any:  # noqa: ARG001
    result = yield
    _fail_on_recorded_violations()
    return result


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item: pytest.Item, nextitem: pytest.Item | None) -> Any:  # noqa: ARG001
    # Fixture finalizers run inside this hook, so a bad call after a fixture's yield lands here.
    result = yield
    _fail_on_recorded_violations()
    return result
