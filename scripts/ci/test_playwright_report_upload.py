"""Contract tests for how a Playwright shard hands its report to the report gate."""

import os
import re
import shutil
import subprocess
import zipfile
from fnmatch import fnmatchcase
from pathlib import Path

import pytest
import yaml

WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/typescript_test.yml"


def _steps(job: str) -> list[dict]:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"][job]["steps"]


def _uploads() -> list[dict]:
    return [step for step in _steps("setup-and-test") if step.get("with", {}).get("path") == "src/frontend/blob-report"]


def _render(template: str, shard: int, total: int, attempt: int = 1) -> str:
    values = {
        "runner.os": "Linux",
        "matrix.shardIndex": shard,
        "matrix.shardTotal": total,
        "needs.determine-test-suite.outputs.shard_count": total,
        "github.run_attempt": attempt,
        "steps.download.outcome": "success",
    }
    return re.sub(r"\$\{\{ ([\w.-]+) \}\}", lambda match: str(values[match[1]]), template)


def _gate(tmp_path: Path, artifacts: list[str], total: int) -> tuple[int, str, set[str]]:
    """Run the gate's own script on these artifacts. Return its exit code, status and the reports it merged."""
    pattern = _render(
        next(step for step in _steps("report-gate") if step.get("id") == "download")["with"]["pattern"], 0, total
    )
    raw = tmp_path / "all-blob-reports-raw"
    raw.mkdir()
    matching = [name for name in artifacts if fnmatchcase(name, pattern)]
    for name in matching:
        # download-artifact puts a single match directly in the target folder.
        folder = raw if len(matching) == 1 else raw / name
        folder.mkdir(exist_ok=True)
        with zipfile.ZipFile(folder / f"{name}.zip", "w") as archive:
            archive.writestr(f"{name}.txt", "")
    tools = tmp_path / "bin"
    tools.mkdir()
    for tool in ("npx", "npm"):
        (tools / tool).write_text("#!/bin/sh\nexit 0\n")
        (tools / tool).chmod(0o755)
    output = tmp_path / "output"
    script = _render(next(step for step in _steps("report-gate") if step.get("id") == "validate")["run"], 0, total)
    result = subprocess.run(  # noqa: S603 - fixed interpreter and repository-owned source
        [shutil.which("bash"), "-c", script],
        cwd=tmp_path,
        env={
            "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}",
            "GITHUB_WORKSPACE": str(tmp_path),
            "GITHUB_OUTPUT": str(output),
            "EXPECTED_REPORTS": str(total),
            "PLAYWRIGHT_VERSION": "0",
            "PLAYWRIGHT_JSON_OUTPUT_NAME": "report.json",
        },
        check=False,
    )
    status = re.search(r"test_status=(\w+)", output.read_text())[1]
    return result.returncode, status, {path.stem for path in (tmp_path / "all-blob-reports").glob("*.txt")}


def test_a_failed_report_upload_is_tried_again_and_then_fails_the_shard() -> None:
    first, second = _uploads()
    assert first["continue-on-error"] is True
    assert second["if"] == f"${{{{ always() && steps.{first['id']}.outcome == 'failure' }}}}"
    # A shard that stays green without its report is skipped by "Re-run failed jobs", so the gate can't recover.
    assert "continue-on-error" not in second
    # A failed upload keeps its name taken: https://github.com/actions/upload-artifact/issues/839
    assert first["with"]["name"] != second["with"]["name"]


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash is required")
@pytest.mark.parametrize("total", [1, 3])
def test_gate_accepts_a_report_from_either_upload(tmp_path, total) -> None:
    first, second = (step["with"]["name"] for step in _uploads())
    names = [_render(first, shard, total) for shard in range(1, total)] + [_render(second, total, total)]
    assert _gate(tmp_path, names, total) == (0, "clean", set(names))


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash is required")
@pytest.mark.parametrize("total", [1, 3])
def test_gate_merges_a_shard_once_when_both_uploads_arrived(tmp_path, total) -> None:
    first, second = (step["with"]["name"] for step in _uploads())
    names = [_render(first, shard, total) for shard in range(1, total + 1)]
    code, status, merged = _gate(tmp_path, [*names, _render(second, 1, total)], total)
    assert (code, status, len(merged)) == (0, "clean", total)


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash is required")
def test_gate_prefers_a_rerun_over_a_second_upload(tmp_path) -> None:
    first, second = (step["with"]["name"] for step in _uploads())
    rerun = _render(first, 1, 2, attempt=2)
    names = [_render(second, 1, 2), rerun, _render(first, 2, 2)]
    assert _gate(tmp_path, names, 2) == (0, "clean", {rerun, _render(first, 2, 2)})


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash is required")
def test_gate_still_fails_when_a_report_is_missing(tmp_path) -> None:
    first = _uploads()[0]["with"]["name"]
    assert _gate(tmp_path, [_render(first, 1, 3), _render(first, 2, 3)], 3) == (1, "failed", set())
