"""Contract tests for conventional pull-request validation and labeling."""

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW_DIR = REPO_ROOT / ".github/workflows"
VALIDATION_PATH = WORKFLOW_DIR / "conventional-labels.yml"
LABEL_PATH = WORKFLOW_DIR / "conventional-labels-on-validation.yml"


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _label_script() -> str:
    workflow = _load(LABEL_PATH)
    step = workflow["jobs"]["label"]["steps"][0]
    return step["with"]["script"]


def test_validation_workflow_is_read_only_and_keeps_required_triggers() -> None:
    workflow = _load(VALIDATION_PATH)
    trigger = workflow[True]

    assert set(trigger) == {"pull_request", "merge_group"}
    assert trigger["pull_request"]["types"] == ["opened", "edited", "synchronize"]
    assert workflow["permissions"] == {"contents": "read", "issues": "read", "pull-requests": "read"}
    step = workflow["jobs"]["validate-pr"]["steps"][0]
    assert step["uses"] == "Namchee/conventional-pr@v0.16.0"
    assert step["with"]["issue"] is False
    assert step["with"]["timeout"] == 15

    source = VALIDATION_PATH.read_text(encoding="utf-8")
    assert "pull_request_target" not in source
    assert "actions/checkout" not in source


def test_label_workflow_is_trusted_handoff_without_untrusted_code_execution() -> None:
    workflow = _load(LABEL_PATH)
    trigger = workflow[True]["workflow_run"]

    assert trigger["workflows"] == ["Validate PR"]
    assert trigger["types"] == ["completed"]
    assert workflow["permissions"] == {"contents": "read", "issues": "write", "pull-requests": "write"}
    assert "actions/checkout" not in LABEL_PATH.read_text(encoding="utf-8")
    assert "download-artifact" not in LABEL_PATH.read_text(encoding="utf-8")

    concurrency = workflow["jobs"]["label"]["concurrency"]
    assert "workflow_run.head_repository.id" in concurrency["group"]
    assert "workflow_run.head_branch" in concurrency["group"]
    assert concurrency["cancel-in-progress"] is False

    script = _label_script()
    assert "pulls.list" in script


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is required")
def test_label_script_accepts_current_pr_and_fails_closed_on_stale_or_ambiguous_data() -> None:
    script = _label_script()
    harness = f"""
const state = {{
  calls: [],
  removeStatus: null,
  run: {{
    name: "Validate PR", conclusion: "success", event: "pull_request",
    created_at: "2026-12-03T15:00:00Z", head_sha: "same-sha", head_branch: "fix/one",
    head_repository: {{ id: 10, owner: {{ login: "langflow-ai" }} }},
    pull_requests: [{{ number: 42, head: {{ sha: "same-sha", ref: "fix/one", repo: {{ id: 10 }} }} }}],
  }},
  pulls: [],
  pullRequest: {{
    number: 42, state: "open", user: {{ type: "User" }}, updated_at: "2026-12-03T14:59:00Z",
    head: {{ sha: "same-sha", ref: "fix/one", repo: {{ id: 10 }} }},
    title: "fix: safe workflow", labels: [],
  }},
}};
const context = {{ repo: {{ owner: "langflow-ai", repo: "langflow" }}, payload: {{ workflow_run: state.run }} }};
const github = {{ rest: {{
  pulls: {{
    list: async () => ({{ data: state.pulls }}),
    get: async () => ({{ data: state.pullRequest }}),
  }},
  issues: {{
    removeLabel: async (args) => {{
      state.calls.push(["remove", args]);
      if (state.removeStatus) throw {{ status: state.removeStatus }};
    }},
    addLabels: async (args) => state.calls.push(["add", args]),
  }},
}} }};
async function invoke() {{
{script}
}}
function reset() {{ state.calls.length = 0; state.removeStatus = null; }}
function assert(condition, message) {{ if (!condition) throw new Error(message); }}

await invoke();
assert(state.calls.length === 1 && state.calls[0][0] === "add", "valid PR was not labeled");
reset();

state.run.pull_requests = [];
state.run.head_repository = {{ id: 20, owner: {{ login: "contributor" }} }};
state.run.head_sha = "fork-sha";
state.run.head_branch = "fix/fork";
state.pulls = [{{ number: 43, head: {{ sha: "fork-sha", ref: "fix/fork", repo: {{ id: 20 }} }} }}];
state.pullRequest = {{
  number: 43, state: "open", user: {{ type: "User" }}, updated_at: "2026-12-03T14:59:00Z",
  head: {{ sha: "fork-sha", ref: "fix/fork", repo: {{ id: 20 }} }}, title: "fix: fork workflow", labels: [],
}};
await invoke();
assert(state.calls.length === 1 && state.calls[0][0] === "add", "fork PR was not labeled through REST fallback");
reset();

state.pullRequest.title = "unrecognized title";
await invoke();
assert(state.calls.length === 0, "unrecognized title mutated labels");
reset();

state.pullRequest.title = "fix: fork workflow";
state.pullRequest.user = {{ type: "Bot" }};
await invoke();
assert(state.calls.length === 0, "bot PR mutated labels");
reset();

state.pullRequest.user = {{ type: "User" }};
state.pullRequest.updated_at = "2026-12-03T15:01:00Z";
state.pullRequest.labels = [{{ name: "lgtm" }}];
await invoke();
assert(state.calls.length === 1 && state.calls[0][0] === "add" &&
  state.calls[0][1].labels[0] === "bug", "unrelated label activity prevented conventional labeling");
reset();

state.pullRequest.labels.push({{ name: "bug" }});
await invoke();
assert(state.calls.length === 0, "already-correct label was rewritten");
reset();

state.pullRequest.title = "fix:";
await invoke();
assert(state.calls.length === 0, "invalid live title mutated labels");
reset();

state.pullRequest.title = "constructor: not a configured type";
await invoke();
assert(state.calls.length === 0, "unconfigured title type mutated labels");
reset();

state.pullRequest.title = "feat(api)!: adopt new endpoint";
await invoke();
assert(state.calls.length === 2 && state.calls[0][0] === "remove" &&
  state.calls[0][1].name === "bug" && state.calls[1][0] === "add" &&
  state.calls[1][1].labels[0] === "enhancement", "live title change did not update the conventional label");
reset();

state.run.pull_requests = [
  {{ number: 43, head: {{ sha: "fork-sha", ref: "fix/fork", repo: {{ id: 20 }} }} }},
  {{ number: 44, head: {{ sha: "fork-sha", ref: "fix/fork", repo: {{ id: 20 }} }} }},
];
await invoke();
assert(state.calls.length === 0, "ambiguous workflow run mutated labels");
reset();

state.run.pull_requests = [{{ number: 43, head: {{ sha: "stale", ref: "fix/fork", repo: {{ id: 20 }} }} }}];
await invoke();
assert(state.calls.length === 0, "stale workflow run mutated labels");
reset();

state.run.pull_requests = [{{ number: 43, head: {{ sha: "fork-sha", ref: "fix/fork", repo: {{ id: 20 }} }} }}];
state.pullRequest.head.repo.id = 21;
await invoke();
assert(state.calls.length === 0, "mismatched head repository mutated labels");
reset();

state.pullRequest.head.repo.id = 20;
state.pullRequest.labels = [{{ name: "bug" }}];
state.removeStatus = 404;
await invoke();
assert(state.calls.length === 2, "404 while removing an old label did not continue");
reset();
state.removeStatus = 500;
let failed = false;
try {{ await invoke(); }} catch {{ failed = true; }}
assert(failed, "non-404 label removal failure did not fail closed");
console.log("conventional label workflow behavior OK");
"""
    result = subprocess.run(  # noqa: S603
        [shutil.which("node"), "--input-type=module"],
        input=harness,
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=True,
    )
    assert result.stdout.strip() == "conventional label workflow behavior OK"
