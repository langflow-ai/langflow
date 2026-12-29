"""Verify candidate release wheels advertise >=3.11,<3.16: accept 3.15, reject 3.16.

Run pip's normal metadata resolver on a supported interpreter in an isolated,
offline, binary-only, ``--no-deps`` dry run targeting Python 3.15 (expected
acceptance of the candidate wheel itself) and Python 3.16 (expected
``Requires-Python`` rejection). No application runtime is executed here.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
import zipfile
from email.parser import BytesParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import Version

EXPECTED_PYTHON = SpecifierSet(">=3.11,<3.16")
ACCEPTED_PYTHON = "3.15"
EXCLUDED_PYTHON = "3.16"


def validate_acceptance(
    result: subprocess.CompletedProcess[str],
    report: dict[str, object],
    distribution: str,
    wheel: Path,
) -> str:
    """Accept only a clean dry-run install of the exact candidate wheel on Python 3.15."""
    errors = [line for line in result.stderr.splitlines() if line.startswith("ERROR:")]
    installs = report.get("install") if isinstance(report, dict) else None
    selected_name = ""
    reported_name = ""
    if isinstance(installs, list) and len(installs) == 1 and isinstance(installs[0], dict):
        item = installs[0]
        metadata = item.get("metadata")
        download_info = item.get("download_info")
        if isinstance(metadata, dict):
            reported_name = str(metadata.get("name", ""))
        if isinstance(download_info, dict):
            url = str(download_info.get("url", ""))
            selected_name = unquote(urlsplit(url).path).rsplit("/", 1)[-1]

    if (
        result.returncode != 0
        or errors
        or not selected_name
        or selected_name != wheel.name
        or canonicalize_name(reported_name) != canonicalize_name(distribution)
    ):
        msg = f"Did not receive the expected Python {ACCEPTED_PYTHON} acceptance for {distribution}"
        raise ValueError(msg)
    return selected_name


def validate_rejection(result: subprocess.CompletedProcess[str], distribution: str) -> None:
    """Accept only pip's Python-version mismatch for this candidate and target."""
    errors = [line for line in result.stderr.splitlines() if line.startswith("ERROR:")]
    rejection = re.fullmatch(
        r"ERROR: Package '([^']+)' requires a different Python: (\S+) not in '([^']+)'",
        errors[0] if len(errors) == 1 else "",
    )
    try:
        rejected_specifier = SpecifierSet(rejection[3]) if rejection is not None else None
    except InvalidSpecifier:
        rejected_specifier = None
    if (
        result.returncode != 1
        or rejection is None
        or canonicalize_name(rejection[1]) != canonicalize_name(distribution)
        or Version(rejection[2]) != Version(EXCLUDED_PYTHON)
        or rejected_specifier != EXPECTED_PYTHON
    ):
        msg = f"Did not receive the expected Python {EXCLUDED_PYTHON} rejection for {distribution}"
        raise ValueError(msg)


def _run_pip_dry_run(
    wheel: Path, python_version: str, report_path: Path | None = None
) -> subprocess.CompletedProcess[str]:
    cmd = [
        sys.executable,
        "-m",
        "pip",
        "--isolated",
        "install",
        "--dry-run",
        "--no-deps",
        "--ignore-installed",
        "--no-index",
        "--only-binary=:all:",
        "--disable-pip-version-check",
        "--no-input",
        "--python-version",
        python_version,
    ]
    if report_path is not None:
        cmd.extend(["--report", str(report_path)])
    cmd.append(str(wheel))
    return subprocess.run(  # noqa: S603
        cmd,
        text=True,
        capture_output=True,
        check=False,
    )


def check_exclusion(wheel_dir: Path, distribution: str) -> dict[str, str]:
    """Validate candidate metadata and verify pip's 3.15 acceptance and 3.16 rejection."""
    wheels = sorted(wheel_dir.glob("*.whl"))
    if len(wheels) != 1:
        msg = f"Expected exactly one wheel in {wheel_dir}, found {len(wheels)}"
        raise ValueError(msg)
    wheel = wheels[0].resolve()
    with zipfile.ZipFile(wheel) as archive:
        names = [name for name in archive.namelist() if name.endswith(".dist-info/METADATA")]
        if len(names) != 1:
            msg = f"Expected exactly one METADATA file in {wheel}"
            raise ValueError(msg)
        metadata = BytesParser().parsebytes(archive.read(names[0]))
    if canonicalize_name(metadata.get("Name", "")) != canonicalize_name(distribution):
        msg = f"Expected {distribution} wheel, got {metadata.get('Name')!r}"
        raise ValueError(msg)
    requires_python = metadata.get("Requires-Python", "")
    try:
        parsed_requires_python = SpecifierSet(requires_python)
    except InvalidSpecifier as exc:
        msg = f"{distribution} Requires-Python is invalid: {requires_python!r}"
        raise ValueError(msg) from exc
    if parsed_requires_python != EXPECTED_PYTHON:
        msg = f"{distribution} Requires-Python must be {EXPECTED_PYTHON}, got {requires_python!r}"
        raise ValueError(msg)

    with tempfile.TemporaryDirectory() as tmp_dir:
        report_file = Path(tmp_dir) / "pip-accept-report.json"
        accept_result = _run_pip_dry_run(wheel, ACCEPTED_PYTHON, report_path=report_file)
        print(accept_result.stdout, end="")
        print(accept_result.stderr, end="")
        accept_report: dict[str, object] = {}
        if report_file.is_file():
            loaded = json.loads(report_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                accept_report = loaded
        selected_artifact = validate_acceptance(accept_result, accept_report, distribution, wheel)

    reject_result = _run_pip_dry_run(wheel, EXCLUDED_PYTHON)
    print(reject_result.stdout, end="")
    print(reject_result.stderr, end="")
    validate_rejection(reject_result, distribution)
    return {
        "distribution": distribution,
        "wheel": wheel.name,
        "selected_artifact": selected_artifact,
        "requires_python": requires_python,
        "accepted_python": ACCEPTED_PYTHON,
        "excluded_python": EXCLUDED_PYTHON,
        "result": "verified-candidate-python-range",
        "pip_rejection": reject_result.stderr.strip(),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheel-dir", type=Path, required=True)
    parser.add_argument("--distribution", choices=["langflow-base", "langflow"], required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        report = check_exclusion(args.wheel_dir, args.distribution)
    except (OSError, ValueError, json.JSONDecodeError, zipfile.BadZipFile) as exc:
        print(f"Candidate Python range check failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(
        f"{args.distribution} accepted Python {ACCEPTED_PYTHON} and rejected Python {EXCLUDED_PYTHON} as required. "
        "No application runtime was tested."
    )


if __name__ == "__main__":
    main()
