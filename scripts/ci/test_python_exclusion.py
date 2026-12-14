"""The metadata exclusion gate accepts only the intended resolver rejection."""

from __future__ import annotations

import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/ci/check_python_exclusion.py"


def wheel(directory: Path, *, name: str = "langflow-base", requires_python: str = ">=3.11,<3.15") -> Path:
    directory.mkdir(exist_ok=True)
    normalized = name.replace("-", "_")
    path = directory / f"{normalized}-1.14.0-py3-none-any.whl"
    info = f"{normalized}-1.14.0.dist-info"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            f"{info}/METADATA",
            f"Metadata-Version: 2.4\nName: {name}\nVersion: 1.14.0\n"
            f"Requires-Python: {requires_python}\nRequires-Dist: unavailable-exclusion-fixture>=1\n",
        )
        archive.writestr(f"{info}/WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
        archive.writestr(f"{info}/RECORD", "")
    return path


def run_gate(directory: Path, distribution: str = "langflow-base") -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        [sys.executable, str(SCRIPT), "--wheel-dir", str(directory), "--distribution", distribution],
        text=True,
        capture_output=True,
        check=False,
    )


@pytest.mark.parametrize("distribution", ["langflow-base", "langflow"])
def test_real_pip_rejection_is_a_passing_metadata_contract(tmp_path: Path, distribution: str) -> None:
    wheel(tmp_path, name=distribution)
    result = run_gate(tmp_path, distribution)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "rejected Python 3.15" in result.stdout
    assert "No application runtime was tested" in result.stdout


@pytest.mark.parametrize("requires_python", [">=3.11,<3.16", ">=3.12,<3.15", ">=3.11"])
def test_wrong_package_python_range_fails(tmp_path: Path, requires_python: str) -> None:
    wheel(tmp_path, requires_python=requires_python)
    result = run_gate(tmp_path)
    assert result.returncode == 1
    assert "Requires-Python" in result.stderr


def test_missing_candidate_fails(tmp_path: Path) -> None:
    result = run_gate(tmp_path)
    assert result.returncode == 1
    assert "exactly one wheel" in result.stderr


def test_wrong_candidate_distribution_fails(tmp_path: Path) -> None:
    wheel(tmp_path, name="langflow-sdk")
    result = run_gate(tmp_path)
    assert result.returncode == 1
    assert "Expected langflow-base" in result.stderr


def test_duplicate_candidates_fail(tmp_path: Path) -> None:
    wheel(tmp_path)
    wheel(tmp_path, name="langflow")
    result = run_gate(tmp_path)
    assert result.returncode == 1
    assert "exactly one wheel" in result.stderr


@pytest.mark.parametrize(
    ("returncode", "stderr"),
    [
        (0, ""),
        (1, "ERROR: Could not find a version that satisfies the requirement missing-dependency"),
        (2, "ERROR: Package 'langflow-base' requires a different Python: 3.15.0 not in '<3.15,>=3.11'"),
        (1, "ERROR: Package 'langflow-base' requires a different Python: 3.14.0 not in '<3.15,>=3.11'"),
        (1, "ERROR: Package 'other-package' requires a different Python: 3.15.0 not in '<3.15,>=3.11'"),
        (
            1,
            "ERROR: Package 'langflow-base' requires a different Python: 3.15.0 not in '<3.16,>=3.11'",
        ),
        (
            1,
            "ERROR: Package 'langflow-base' requires a different Python: 3.15.0 not in '<3.15,>=3.11'\n"
            "ERROR: Network failure",
        ),
    ],
)
def test_unexpected_resolver_outcomes_fail(returncode: int, stderr: str) -> None:
    from scripts.ci.check_python_exclusion import validate_rejection

    result = subprocess.CompletedProcess([], returncode, "", stderr)
    with pytest.raises(ValueError, match=r"expected Python 3\.15 rejection"):
        validate_rejection(result, "langflow-base")
