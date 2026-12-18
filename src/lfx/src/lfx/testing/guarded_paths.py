"""Decide which test files the strict-mock guard checks."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

_GUARDED_DIR_PARTS = ("tests", "unit", "components")
_BUNDLES_DIR = "bundles"
_TESTS_DIR = "tests"


def is_guarded_test(path: Path) -> bool:
    """Return True for component tests (backend, lfx) and bundle tests."""
    parts = path.parts
    for i in range(len(parts) - 2):
        if parts[i : i + 3] == _GUARDED_DIR_PARTS:
            return True
        if parts[i] == _BUNDLES_DIR and parts[i + 2] == _TESTS_DIR:
            return True
    return False
