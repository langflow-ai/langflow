"""Keep package requirements and release Python coverage aligned."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest
import tomllib
import yaml
from packaging.specifiers import SpecifierSet

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
SUPPORTED = {"3.11", "3.12", "3.13", "3.14"}
EXPERIMENTAL = "3.15"


def workflow(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text())


@pytest.mark.parametrize("member", [".", "src/backend/base"])
def test_application_metadata_advertises_only_supported_python(member: str) -> None:
    project = tomllib.loads((REPO_ROOT / member / "pyproject.toml").read_text())["project"]
    versions = SpecifierSet(project["requires-python"])
    assert versions == SpecifierSet(">=3.11,<3.15")
    assert all(version in versions for version in SUPPORTED)
    assert "3.15.2" not in versions


@pytest.mark.parametrize("member", ["src/lfx", "src/sdk", "src/langflow-stepflow"])
def test_independent_packages_keep_their_existing_python_range(member: str) -> None:
    project = tomllib.loads((REPO_ROOT / member / "pyproject.toml").read_text())["project"]
    versions = SpecifierSet(project["requires-python"])
    assert versions == SpecifierSet(">=3.11,<3.16")


def test_workspace_lock_and_application_profiles_exclude_unsupported_python() -> None:
    lock = tomllib.loads((REPO_ROOT / "uv.lock").read_text())
    assert SpecifierSet(lock["requires-python"]) == SpecifierSet(">=3.11,<3.15")
    profiles = json.loads((REPO_ROOT / "scripts/ci/bundle_profiles.json").read_text())
    for profile in profiles["profiles"].values():
        assert SpecifierSet(profile["python"]) == SpecifierSet(">=3.11,<3.15")


@pytest.mark.parametrize(
    "name",
    ["ci.yml", "python_test.yml", "backend-unit-tests.yml", "store_pytest_durations.yml", "integration_tests.yml"],
)
def test_workspace_ci_defaults_use_only_supported_python(name: str) -> None:
    for event in workflow(name)[True].values():
        if not isinstance(event, dict):
            continue
        inputs = event.get("inputs", {})
        if "python-versions" in inputs:
            versions = set(ast.literal_eval(inputs["python-versions"]["default"]))
            assert {"3.11", "3.14"} <= versions <= SUPPORTED


@pytest.mark.parametrize(("name", "job"), [("release.yml", "ci"), ("nightly_build.yml", "backend-unit-tests")])
def test_release_and_nightly_request_every_supported_python_version(name: str, job: str) -> None:
    versions = ast.literal_eval(workflow(name)["jobs"][job]["with"]["python-versions"])
    assert set(versions) == SUPPORTED


def test_application_installation_gate_runs_only_supported_versions() -> None:
    jobs = workflow("cross-platform-test.yml")["jobs"]
    stable = jobs["test-installation-stable"]
    assert "test-installation-experimental" not in jobs
    assert not stable.get("continue-on-error", False)
    for os_name in ("linux", "macos", "windows"):
        assert {
            leg["python-version"] for leg in stable["strategy"]["matrix"]["include"] if leg["os"] == os_name
        } == SUPPORTED
    summary = jobs["test-summary"]
    assert "test-installation-stable" in summary["needs"]
    assert "test-base-runtime" in summary["needs"]
    assert "test-installation-experimental" not in summary["needs"]
    assert "3.15" not in str(summary)
    for name in ("release.yml", "release_nightly.yml"):
        assert workflow(name)["jobs"]["test-cross-platform"]["uses"] == "./.github/workflows/cross-platform-test.yml"


@pytest.mark.parametrize(
    ("name", "job_names"),
    [
        ("backend-unit-tests.yml", ["test", "report"]),
        ("python_test.yml", ["bundle-guarded-tests", "integration-tests", "lfx-tests", "test-cli"]),
        ("integration_tests.yml", ["integration-tests"]),
        ("release-lfx.yml", ["run-tests"]),
        ("lint-py.yml", ["lint"]),
    ],
)
def test_workspace_test_jobs_have_no_unsupported_or_optional_legs(name: str, job_names: list[str]) -> None:
    jobs = workflow(name)["jobs"]
    for job_name in job_names:
        job = jobs[job_name]
        assert not job.get("continue-on-error", False), (name, job_name)
        assert job["strategy"]["fail-fast"] is False, (name, job_name)
        assert EXPERIMENTAL not in str(job["strategy"]["matrix"]), (name, job_name)
        assert "Experimental" not in job["name"], (name, job_name)
        assert not any(step.get("uses") == "./.github/actions/setup-python-preview" for step in job["steps"]), (
            name,
            job_name,
        )


def test_release_inventory_requires_runtime_checks_and_metadata_exclusion() -> None:
    jobs = workflow("release-inventory-gate.yml")["jobs"]
    for name in ("python-base-inventory", "python-inventory"):
        job = jobs[name]
        assert set(job["strategy"]["matrix"]["python-version"]) == SUPPORTED
        assert not job.get("continue-on-error", False)
        assert job["strategy"]["fail-fast"] is False
    for name in ("downstream-bundle-profiles", "image-inventory"):
        assert not jobs[name].get("continue-on-error", False)

    assert "python-experimental-install" not in jobs
    contract = jobs["python-metadata-exclusion"]
    assert "metadata exclusion" in contract["name"]
    assert not contract.get("continue-on-error", False)
    assert contract["strategy"]["fail-fast"] is False
    assert set(contract["strategy"]["matrix"]["distribution"]) == {"langflow-base", "langflow"}
    setup = next(step for step in contract["steps"] if step.get("uses") == "actions/setup-python@v7")
    assert setup["with"]["python-version"] in SUPPORTED
    check = next(step for step in contract["steps"] if step.get("id") == "exclusion")
    assert "continue-on-error" not in check
    assert "check_python_exclusion.py" in check["run"]
    assert "--wheel-dir candidate-dist" in check["run"]
    assert "check_release_inventory.py" not in str(contract)


def test_python_support_contract_runs_in_pr_ci() -> None:
    config = workflow("sqlite-runtime.yml")
    assert "scripts/ci/test_python_support.py" in config[True]["pull_request"]["paths"]
    assert ".github/workflows/release-inventory-gate.yml" in config[True]["pull_request"]["paths"]
    assert any(
        "scripts/ci/test_python_support.py" in step.get("run", "")
        for job in config["jobs"].values()
        for step in job["steps"]
    )


def test_backend_coverage_runs_on_the_newest_supported_python() -> None:
    text = (WORKFLOWS / "backend-unit-tests.yml").read_text()
    assert "if [ \"$PYTHON_VERSION\" == '3.14' ]; then" in text
    job = workflow("backend-unit-tests.yml")["jobs"]["test"]
    upload = next(step for step in job["steps"] if step.get("name") == "Upload coverage to Codecov")
    assert upload["if"] == "inputs.publish-coverage && matrix.python-version == '3.14'"


@pytest.mark.parametrize(
    ("name", "job_name", "version_key"),
    [
        ("sqlite-runtime.yml", "native-wheels", "python"),
        ("cross-bundle-test.yml", "bundle", "python-version"),
        ("release_bundles.yml", "test-install", "python-version"),
    ],
)
def test_independent_experimental_runtime_signals_remain_nonblocking(
    name: str, job_name: str, version_key: str
) -> None:
    job = workflow(name)["jobs"][job_name]
    assert EXPERIMENTAL in str(job["strategy"]["matrix"])
    assert job["continue-on-error"] == f"${{{{ matrix.{version_key} == '3.15' }}}}"
    assert job["name"].startswith(f"${{{{ matrix.{version_key} == '3.15' && 'Experimental / ' || '' }}}}")
    assert job["strategy"]["fail-fast"] is False
    assert not any("uv sync" in step.get("run", "") for step in job["steps"])
