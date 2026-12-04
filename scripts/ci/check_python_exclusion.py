"""Check that a release wheel explicitly excludes Python 3.15.

Run pip's normal metadata resolver on a supported interpreter, targeting 3.15.
This is an offline, binary-only dry run: no application or dependencies are
installed, built, imported or claimed to support that interpreter.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import zipfile
from email.parser import BytesParser
from pathlib import Path

from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import Version

EXPECTED_PYTHON = SpecifierSet(">=3.11,<3.15")
EXCLUDED_PYTHON = "3.15"


def validate_rejection(result: subprocess.CompletedProcess[str], distribution: str) -> None:
    """Accept only pip's Python-version mismatch for this candidate and target."""
    errors = [line for line in result.stderr.splitlines() if line.startswith("ERROR:")]
    rejection = re.fullmatch(
        r"ERROR: Package '([^']+)' requires a different Python: (\S+) not in '([^']+)'",
        errors[0] if len(errors) == 1 else "",
    )
    if (
        result.returncode != 1
        or rejection is None
        or canonicalize_name(rejection[1]) != canonicalize_name(distribution)
        or Version(rejection[2]) != Version(EXCLUDED_PYTHON)
        or SpecifierSet(rejection[3]) != EXPECTED_PYTHON
    ):
        msg = f"Did not receive the expected Python {EXCLUDED_PYTHON} rejection for {distribution}"
        raise ValueError(msg)


def check_exclusion(wheel_dir: Path, distribution: str) -> dict[str, str]:
    """Validate candidate metadata and exercise pip's Requires-Python rejection."""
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
    if SpecifierSet(requires_python) != EXPECTED_PYTHON:
        msg = f"{distribution} Requires-Python must be {EXPECTED_PYTHON}, got {requires_python!r}"
        raise ValueError(msg)

    result = subprocess.run(  # noqa: S603
        [
            sys.executable,
            "-m",
            "pip",
            "--isolated",
            "install",
            "--dry-run",
            "--ignore-installed",
            "--no-index",
            "--only-binary=:all:",
            "--disable-pip-version-check",
            "--no-input",
            "--python-version",
            EXCLUDED_PYTHON,
            str(wheel),
        ],
        text=True,
        capture_output=True,
        check=False,
    )
    print(result.stdout, end="")
    print(result.stderr, end="")
    validate_rejection(result, distribution)
    return {
        "distribution": distribution,
        "wheel": wheel.name,
        "requires_python": requires_python,
        "excluded_python": EXCLUDED_PYTHON,
        "result": "expected-python-rejection",
        "pip_rejection": result.stderr.strip(),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheel-dir", type=Path, required=True)
    parser.add_argument("--distribution", choices=["langflow-base", "langflow"], required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        report = check_exclusion(args.wheel_dir, args.distribution)
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        print(f"Metadata exclusion check failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"{args.distribution} rejected Python {EXCLUDED_PYTHON} as required. No application runtime was tested.")


if __name__ == "__main__":
    main()
