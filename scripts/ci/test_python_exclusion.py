"""The candidate Python range gate verifies 3.15 acceptance and 3.16 rejection."""

from __future__ import annotations

import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/ci/check_python_exclusion.py"


def wheel(directory: Path, *, name: str = "langflow-base", requires_python: str = ">=3.11,<3.16") -> Path:
    directory.mkdir(exist_ok=True)
    normalized = name.replace("-", "_")
    path = directory / f"{normalized}-1.15.0-py3-none-any.whl"
    info = f"{normalized}-1.15.0.dist-info"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            f"{info}/METADATA",
            f"Metadata-Version: 2.4\nName: {name}\nVersion: 1.15.0\n"
            f"Requires-Python: {requires_python}\nRequires-Dist: unavailable-exclusion-fixture>=1\n",
        )
        archive.writestr(f"{info}/WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
        archive.writestr(f"{info}/RECORD", "")
    return path


def run_gate(
    directory: Path,
    distribution: str = "langflow-base",
    output: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    cmd = [sys.executable, str(SCRIPT), "--wheel-dir", str(directory), "--distribution", distribution]
    if output is not None:
        cmd.extend(["--output", str(output)])
    return subprocess.run(  # noqa: S603
        cmd,
        text=True,
        capture_output=True,
        check=False,
    )


@pytest.mark.parametrize("distribution", ["langflow-base", "langflow"])
def test_real_pip_accepts_315_and_rejects_316_for_candidate_wheel(tmp_path: Path, distribution: str) -> None:
    wheel_dir = tmp_path / "dist"
    built = wheel(wheel_dir, name=distribution)
    report_path = tmp_path / "report.json"

    result = run_gate(wheel_dir, distribution, output=report_path)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "accepted Python 3.15 and rejected Python 3.16" in result.stdout
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["distribution"] == distribution
    assert report["wheel"] == built.name
    assert report["selected_artifact"] == built.name
    assert report["accepted_python"] == "3.15"
    assert report["excluded_python"] == "3.16"
    assert report["result"] == "verified-candidate-python-range"


@pytest.mark.parametrize(
    "requires_python",
    [">=3.11,<3.15", ">=3.11,<3.17", ">=3.12,<3.16", ">=3.11", "not-a-valid-specifier"],
)
def test_wrong_or_malformed_package_python_range_fails(tmp_path: Path, requires_python: str) -> None:
    wheel(tmp_path, requires_python=requires_python)
    result = run_gate(tmp_path)
    assert result.returncode == 1
    assert "Requires-Python" in result.stderr or "InvalidSpecifier" in result.stderr or "failed" in result.stderr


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
    ("returncode", "stderr", "report"),
    [
        (1, "ERROR: Package 'langflow-base' requires a different Python", {"install": []}),
        (0, "ERROR: Unexpected resolver error", {"install": []}),
        (0, "", {"install": []}),
        (
            0,
            "",
            {
                "install": [
                    {
                        "metadata": {"name": "other-package"},
                        "download_info": {"url": "file:///tmp/langflow_base-1.15.0-py3-none-any.whl"},
                    }
                ]
            },
        ),
        (
            0,
            "",
            {
                "install": [
                    {
                        "metadata": {"name": "langflow-base"},
                        "download_info": {"url": "file:///tmp/wrong_wheel-1.15.0-py3-none-any.whl"},
                    }
                ]
            },
        ),
    ],
)
def test_unexpected_acceptance_outcomes_fail(
    tmp_path: Path,
    returncode: int,
    stderr: str,
    report: dict,
) -> None:
    from scripts.ci.check_python_exclusion import validate_acceptance

    candidate = tmp_path / "langflow_base-1.15.0-py3-none-any.whl"
    result = subprocess.CompletedProcess([], returncode, "", stderr)
    with pytest.raises(ValueError, match=r"expected Python 3\.15 acceptance"):
        validate_acceptance(result, report, "langflow-base", candidate)


@pytest.mark.parametrize(
    ("returncode", "stderr"),
    [
        (0, ""),
        (1, "ERROR: Could not find a version that satisfies the requirement missing-dependency"),
        (2, "ERROR: Package 'langflow-base' requires a different Python: 3.16.0 not in '<3.16,>=3.11'"),
        (1, "ERROR: Package 'langflow-base' requires a different Python: 3.15.0 not in '<3.16,>=3.11'"),
        (1, "ERROR: Package 'other-package' requires a different Python: 3.16.0 not in '<3.16,>=3.11'"),
        (
            1,
            "ERROR: Package 'langflow-base' requires a different Python: 3.16.0 not in '<3.15,>=3.11'",
        ),
        (
            1,
            "ERROR: Package 'langflow-base' requires a different Python: 3.16.0 not in '<3.16,>=3.11'\n"
            "ERROR: Network failure",
        ),
    ],
)
def test_unexpected_rejection_outcomes_fail(returncode: int, stderr: str) -> None:
    from scripts.ci.check_python_exclusion import validate_rejection

    result = subprocess.CompletedProcess([], returncode, "", stderr)
    with pytest.raises(ValueError, match=r"expected Python 3\.16 rejection"):
        validate_rejection(result, "langflow-base")
