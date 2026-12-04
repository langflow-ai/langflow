"""Strict-mock guard: fail component tests whose mocks accept calls the real library would not.

A plain ``MagicMock`` accepts any arguments, so a test that mocks a third-party class keeps
passing after the library renames a parameter (Cassandra Graph's ``node_table`` ->
``table_name``, #16210). This pytest plugin finds mocks installed without ``spec``/``autospec``
through ``mock.patch``, ``patch.object`` or ``monkeypatch.setattr`` in place of a third-party
callable, and checks every call to them against the real callable. For pydantic models it
also flags kwargs that are neither fields nor aliases, which the model would silently drop,
and required fields the call omits.

Enable it with ``-p lfx.testing.strict_mocks``. It only engages for tests under
``tests/unit/components/`` and ``bundles/<name>/tests/``.
"""

from __future__ import annotations

from typing import Any

import pytest

from lfx.testing.guarded_paths import is_guarded_test
from lfx.testing.mock_interception import install, record_violations, take_recorded_violations, uninstall

__all__ = ["install", "is_guarded_test", "record_violations", "uninstall"]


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
    violations = take_recorded_violations()
    if not violations:
        return
    details = "\n".join(f"  - {violation}" for violation in violations)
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
