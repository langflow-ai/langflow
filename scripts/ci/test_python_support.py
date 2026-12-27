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
def test_workspace_ci_defaults_keep_required_matrices_on_supported_python(name: str) -> None:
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


def test_application_installation_gate_isolates_experimental_preview_from_required_stable_jobs() -> None:
    stable_jobs = workflow("cross-platform-test.yml")["jobs"]
    stable = stable_jobs["test-installation-stable"]
    base_stable = stable_jobs["test-base-runtime"]
    assert not stable.get("continue-on-error", False)
    assert not base_stable.get("continue-on-error", False)
    assert "test-installation-experimental" not in stable_jobs
    assert "test-base-runtime-experimental" not in stable_jobs
    for os_name in ("linux", "macos", "windows"):
        assert {
            leg["python-version"] for leg in stable["strategy"]["matrix"]["include"] if leg["os"] == os_name
        } == SUPPORTED

    stable_summary = stable_jobs["test-summary"]
    assert "test-installation-stable" in stable_summary["needs"]
    assert "test-base-runtime" in stable_summary["needs"]

    exp_jobs = workflow("cross-platform-test-experimental.yml")["jobs"]
    for exp_name in ("test-installation-experimental", "test-base-runtime-experimental"):
        exp = exp_jobs[exp_name]
        assert exp["continue-on-error"] is True, exp_name
        assert exp["strategy"]["fail-fast"] is False, exp_name
        assert "Experimental" in exp["name"], exp_name
        legs = exp["strategy"]["matrix"]["include"]
        assert {(leg["os"], leg["arch"], leg["python-version"]) for leg in legs} == {
            ("linux", "amd64", EXPERIMENTAL),
            ("windows", "amd64", EXPERIMENTAL),
            ("macos", "arm64", EXPERIMENTAL),
        }

    exp_summary = exp_jobs["test-summary"]
    assert {"test-installation-experimental", "test-base-runtime-experimental"} <= set(exp_summary["needs"])
    summary_script = "\n".join(step.get("run", "") for step in exp_summary["steps"])
    assert "experimental" in summary_script.lower()
    for name in ("release.yml", "release_nightly.yml"):
        caller_jobs = workflow(name)["jobs"]
        assert caller_jobs["test-cross-platform"]["uses"] == "./.github/workflows/cross-platform-test.yml"
        assert (
            caller_jobs["test-cross-platform-experimental"]["uses"]
            == "./.github/workflows/cross-platform-test-experimental.yml"
        )


@pytest.mark.parametrize(
    ("name", "stable_jobs", "preview_jobs"),
    [
        ("backend-unit-tests.yml", ["test", "report"], []),
        ("backend-unit-tests-experimental.yml", [], ["test-experimental", "report-experimental"]),
        ("python_test.yml", ["bundle-guarded-tests", "integration-tests", "lfx-tests", "test-cli"], []),
        (
            "python_test_experimental.yml",
            [],
            [
                "bundle-guarded-tests-experimental",
                "integration-tests-experimental",
                "lfx-tests-experimental",
                "test-cli-experimental",
            ],
        ),
        ("integration_tests.yml", ["integration-tests"], ["integration-tests-experimental"]),
        ("release-lfx.yml", ["run-tests"], []),
    ],
)
def test_workspace_test_jobs_keep_stable_required_and_isolate_experimental_preview(
    name: str,
    stable_jobs: list[str],
    preview_jobs: list[str],
) -> None:
    jobs = workflow(name)["jobs"]
    for job_name in stable_jobs:
        job = jobs[job_name]
        assert not job.get("continue-on-error", False), (name, job_name)
        assert job["strategy"]["fail-fast"] is False, (name, job_name)
        assert EXPERIMENTAL not in str(job["strategy"]["matrix"]), (name, job_name)
        assert "Experimental" not in job["name"], (name, job_name)
        assert not any(step.get("uses") == "./.github/actions/setup-python-preview" for step in job["steps"]), (
            name,
            job_name,
        )

    for job_name in preview_jobs:
        job = jobs[job_name]
        assert job.get("continue-on-error") is True, (name, job_name)
        assert "Experimental" in job["name"], (name, job_name)
        if "strategy" in job:
            assert job["strategy"]["fail-fast"] is False, (name, job_name)
        assert not any("codecov" in str(step.get("uses", "")).lower() for step in job.get("steps", [])), (
            name,
            job_name,
        )


def test_release_inventory_preserves_required_stable_checks_and_isolates_preview() -> None:
    jobs = workflow("release-inventory-gate.yml")["jobs"]
    for name in ("python-base-inventory", "python-inventory"):
        job = jobs[name]
        assert set(job["strategy"]["matrix"]["python-version"]) == SUPPORTED
        assert not job.get("continue-on-error", False)
        assert job["strategy"]["fail-fast"] is False
    for name in ("downstream-bundle-profiles", "image-inventory"):
        assert not jobs[name].get("continue-on-error", False)

    base_preview = jobs["python-base-inventory-experimental"]
    assert base_preview["continue-on-error"] is True
    assert "Experimental" in base_preview["name"]
    assert base_preview["if"] == "${{ inputs.base-artifact-name != '' }}"

    full_preview = jobs["python-inventory-experimental"]
    assert full_preview["continue-on-error"] is True
    assert "Experimental" in full_preview["name"]
    assert full_preview["if"] == "${{ inputs.main-artifact-name != '' }}"
    assert full_preview["strategy"]["fail-fast"] is False
    assert full_preview["strategy"]["matrix"]["profile"] == ["python-default", "python-full"]

    contract = jobs["python-metadata-exclusion"]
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


def test_backend_coverage_follows_the_supported_floor() -> None:
    text = (WORKFLOWS / "backend-unit-tests.yml").read_text()
    assert "if [ \"$PYTHON_VERSION\" == '3.11' ]; then" in text
    job = workflow("backend-unit-tests.yml")["jobs"]["test"]
    upload = next(step for step in job["steps"] if step.get("name") == "Upload coverage to Codecov")
    assert upload["if"] == "inputs.publish-coverage && matrix.python-version == '3.11'"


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
