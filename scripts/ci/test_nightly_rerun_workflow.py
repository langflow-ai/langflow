"""Contract tests for the automatic re-run of a nightly that a test job blocked."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

WORKFLOW_DIR = Path(__file__).resolve().parents[2] / ".github/workflows"
PUBLISH = "Run Nightly Langflow Build"
BACKEND = "Run Backend Unit Tests / build / Unit Tests - Python 3.14 - Group 10"
FRONTEND = "Run Frontend Tests - Linux / Playwright Tests - Shard 1"
WINDOWS = "Run Frontend Tests - Windows / Validate Playwright reports"


def _load(name: str) -> dict:
    return yaml.safe_load((WORKFLOW_DIR / name).read_text(encoding="utf-8"))


def _step() -> dict:
    return _load("nightly_rerun.yml")["jobs"]["rerun"]["steps"][0]


def _reruns(jobs: list[tuple[str, str]]) -> int:
    """Run the workflow's own script against these jobs and count the re-runs it asks for."""
    listed = json.dumps([{"name": name, "conclusion": result, "html_url": "url"} for name, result in jobs])
    harness = f"""
let calls = 0;
const summary = new Proxy({{}}, {{ get: (_, name) => (name === "write" ? async () => {{}} : () => summary) }});
const core = {{ info: () => {{}}, warning: () => {{}}, summary }};
const context = {{ repo: {{ owner: "o", repo: "r" }}, payload: {{ workflow_run: {{ id: 1, html_url: "url" }} }} }};
const github = {{
  paginate: async () => {listed},
  rest: {{ actions: {{ reRunWorkflowFailedJobs: async () => {{ calls += 1; }} }} }},
}};
async function invoke() {{
{_step()["with"]["script"]}
}}
await invoke();
console.log(calls);
"""
    result = subprocess.run(  # noqa: S603 - fixed interpreter and repository-owned source
        [shutil.which("node"), "--input-type=module", "-"], input=harness, text=True, capture_output=True, check=True
    )
    return int(result.stdout)


def test_only_a_failed_first_attempt_of_a_scheduled_nightly_is_considered() -> None:
    workflow = _load("nightly_rerun.yml")
    assert workflow[True]["workflow_run"] == {"workflows": [_load("nightly_build.yml")["name"]], "types": ["completed"]}
    condition = workflow["jobs"]["rerun"]["if"]
    for part in ("event == 'schedule'", "conclusion == 'failure'", "run_attempt == 1"):
        assert f"github.event.workflow_run.{part}" in condition


def test_workflow_can_only_write_actions_and_runs_no_repository_code() -> None:
    workflow = _load("nightly_rerun.yml")
    assert workflow["permissions"] == {"contents": "read"}
    assert workflow["jobs"]["rerun"]["permissions"] == {"actions": "write"}
    assert len(workflow["jobs"]["rerun"]["steps"]) == 1
    assert _step()["uses"].startswith("actions/github-script@")


def test_job_names_match_the_nightly_build() -> None:
    """The script finds jobs by name, so a rename in nightly_build.yml would silently turn it off."""
    jobs = _load("nightly_build.yml")["jobs"]
    script = _step()["with"]["script"]
    assert json.loads(re.search(r"PUBLISH = (.+);", script)[1]) == jobs["release-nightly-build"]["name"]
    # The publish job requires "success" from exactly these jobs.
    required = set(re.findall(r"needs\.([\w-]+)\.result == 'success'", jobs["release-nightly-build"]["if"]))
    tests = required - {"validate-inputs", "create-nightly-tag"}
    assert set(json.loads(re.search(r"GATES = (.+);", script)[1])) == {jobs[job]["name"] for job in tests}


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is required")
@pytest.mark.parametrize(
    ("jobs", "expected"),
    [
        pytest.param([(BACKEND, "failure"), (PUBLISH, "skipped")], 1, id="backend-failure"),
        pytest.param([(FRONTEND, "timed_out"), (PUBLISH, "skipped")], 1, id="frontend-timeout"),
        pytest.param([(BACKEND, "failure"), (f"{PUBLISH} / Publish", "failure")], 0, id="publishing-started"),
        pytest.param([(BACKEND, "failure"), (f"{PUBLISH} / Publish", "success")], 0, id="published"),
        pytest.param([(BACKEND, "failure")], 0, id="publish-state-unknown"),
        pytest.param([(WINDOWS, "failure"), (PUBLISH, "skipped")], 0, id="only-a-job-that-does-not-gate"),
        pytest.param([(BACKEND, "cancelled"), (PUBLISH, "skipped")], 0, id="cancelled"),
    ],
)
def test_reruns_once_only_when_tests_blocked_the_publish(jobs, expected) -> None:
    assert _reruns(jobs) == expected


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash is required")
def test_report_job_keeps_the_newest_attempt_of_each_group(tmp_path) -> None:
    jobs = _load("backend-unit-tests.yml")["jobs"]
    upload = next(step for step in jobs["test"]["steps"] if "Upload test evidence" in step.get("name", ""))
    assert upload["with"]["name"].endswith("-g${{ matrix.group }}-a${{ github.run_attempt }}")

    for name in ("g1-a1", "g1-a2", "g2-a1", "g8-a2", "g8-a10", "g10-a1"):
        (tmp_path / "results" / f"backend-results-abc-{name}").mkdir(parents=True)
    keep = next(step for step in jobs["report"]["steps"] if "newest attempt" in step.get("name", ""))
    subprocess.run([shutil.which("bash"), "-e", "-c", keep["run"]], cwd=tmp_path, check=True)  # noqa: S603

    kept = {path.name.removeprefix("backend-results-abc-") for path in (tmp_path / "results").iterdir()}
    assert kept == {"g1-a2", "g2-a1", "g8-a10", "g10-a1"}
