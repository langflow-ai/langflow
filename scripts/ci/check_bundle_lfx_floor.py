"""Check a bundle against the oldest final lfx release its pin admits.

CI installs each bundle next to the in-repo lfx, so a bundle could import an lfx symbol newer than
its ``lfx>=X`` floor and still pass, while a fresh install resolves the bundle with that older lfx.

    python check_bundle_lfx_floor.py floor <bundle_dir>
        Print the oldest final lfx release on PyPI that the bundle's lfx requirement admits, or
        nothing when the line has no final release yet.
    python check_bundle_lfx_floor.py import-check <bundle_dir>
        Run with the interpreter that has the bundle and that lfx installed: import every module of
        the bundle and fail on any import error. Only the metapackage, whose provider SDKs are
        extras, may skip a module for a missing third-party SDK.
"""

from __future__ import annotations

import argparse
import importlib
import json
import pkgutil
import sys
import urllib.request
from importlib.metadata import version as installed_version
from pathlib import Path
from typing import TYPE_CHECKING

import tomllib

if TYPE_CHECKING:
    from collections.abc import Iterable

    from packaging.requirements import Requirement
    from packaging.version import Version

PYPI_LFX_URL = "https://pypi.org/pypi/lfx/json"


def _project(pyproject: Path) -> dict:
    return tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]


def lfx_requirement(pyproject: Path) -> Requirement:
    from packaging.requirements import Requirement

    for dependency in _project(pyproject).get("dependencies", []):
        requirement = Requirement(dependency)
        if requirement.name == "lfx":
            return requirement
    msg = f"{pyproject}: no lfx dependency"
    raise SystemExit(msg)


def oldest_final_lfx(requirement: Requirement, versions: Iterable[str]) -> Version | None:
    """Return the oldest final release the requirement admits; a ``1.14.0.dev0`` floor means 1.14.0.

    None means the line has no final release yet: ``make patch`` moves every pin to the new line's
    ``.dev0``, and until its release only nightlies match.
    """
    from packaging.version import InvalidVersion, Version

    finals = []
    for raw in versions:
        try:
            candidate = Version(raw)
        except InvalidVersion:
            continue
        if not candidate.is_prerelease and requirement.specifier.contains(candidate, prereleases=True):
            finals.append(candidate)
    return min(finals, default=None)


def published_lfx_versions() -> list[str]:
    with urllib.request.urlopen(PYPI_LFX_URL, timeout=30) as response:  # noqa: S310 - fixed https URL
        releases = json.load(response)["releases"]
    # A release whose every file was yanked cannot be installed.
    return [release for release, files in releases.items() if any(not file.get("yanked") for file in files)]


def bundle_packages(pyproject: Path) -> tuple[list[str], bool]:
    """Return the packages a bundle registers, and whether its provider SDKs are optional extras.

    Only the metapackage registers ``lfx.bundles``, and only it leaves provider SDKs to extras.
    """
    entry_points = _project(pyproject).get("entry-points", {})
    metapackage = not entry_points.get("langflow.extensions") and bool(entry_points.get("lfx.bundles"))
    values = entry_points.get("lfx.bundles" if metapackage else "langflow.extensions", {}).values()
    return sorted({value.split(":", 1)[0] for value in values}), metapackage


def _is_missing_optional_sdk(error: BaseException, packages: Iterable[str]) -> bool:
    """Tell a provider SDK the install left out from an lfx gap or a module missing from the bundle."""
    if not isinstance(error, ModuleNotFoundError) or not error.name:
        return False
    owned = {"lfx", *(package.split(".")[0] for package in packages)}
    return error.name.split(".")[0] not in owned


def _module_names(package_name: str) -> list[str]:
    package = importlib.import_module(package_name)
    walked = pkgutil.walk_packages(package.__path__, prefix=f"{package_name}.", onerror=lambda _name: None)
    return [package_name, *(info.name for info in walked)]


def import_failures(packages: list[str], *, optional_sdks: bool) -> tuple[list[str], list[str]]:
    """Import every module of the packages; return the failures and the modules skipped for a missing SDK."""
    failures: list[str] = []
    skipped: list[str] = []

    def record(name: str, error: Exception) -> None:
        target = skipped if optional_sdks and _is_missing_optional_sdk(error, packages) else failures
        target.append(f"{name}: {type(error).__name__}: {error}")

    for package_name in packages:
        try:
            names = _module_names(package_name)
        except Exception as error:  # noqa: BLE001 - every import error is reported, not raised
            record(package_name, error)
            continue
        for name in names:
            try:
                importlib.import_module(name)
            except Exception as error:  # noqa: BLE001 - every import error is reported, not raised
                record(name, error)
    return failures, skipped


def _floor(bundle_dir: Path) -> int:
    requirement = lfx_requirement(bundle_dir / "pyproject.toml")
    floor = oldest_final_lfx(requirement, published_lfx_versions())
    if floor is None:
        print(f"::notice::No final lfx release satisfies {requirement} yet; nothing to check.", file=sys.stderr)
        return 0
    print(floor)
    return 0


def _import_check(bundle_dir: Path) -> int:
    packages, optional_sdks = bundle_packages(bundle_dir / "pyproject.toml")
    failures, skipped = import_failures(packages, optional_sdks=optional_sdks)
    print(f"lfx {installed_version('lfx')}: checked {', '.join(packages)}")
    for line in skipped:
        print(f"  skipped, optional SDK not installed: {line}")
    for line in failures:
        print(f"  FAILED: {line}", file=sys.stderr)
    return 1 if failures else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["floor", "import-check"])
    parser.add_argument("bundle_dir", type=Path)
    args = parser.parse_args(argv)
    return _floor(args.bundle_dir) if args.command == "floor" else _import_check(args.bundle_dir)


if __name__ == "__main__":
    sys.exit(main())
