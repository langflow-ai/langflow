"""Check a bundle against the oldest final lfx release its pin admits.

CI installs each bundle next to the in-repo lfx, so a bundle could import an lfx symbol newer than
its ``lfx>=X`` floor and still pass, while a fresh install resolves the bundle with that older lfx.

    python check_bundle_lfx_floor.py floor <bundle_dir>
        Print the oldest final lfx release on PyPI that the bundle's lfx requirement admits, or
        nothing when the line has no final release yet.
    python check_bundle_lfx_floor.py import-check <bundle_dir>
        Run with the interpreter that has the bundle and that lfx installed: import every module of
        the bundle and fail on any import error. A module may be skipped only for a missing
        third-party module that an extra provides: any one for the metapackage, whose provider SDKs
        are all extras, and the ones named in the extras for another bundle.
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


def _extra_modules(project: dict) -> frozenset[str]:
    """Return the top-level modules only the extras provide, named after their distributions."""
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name

    installed = {canonicalize_name(project["name"])}
    installed |= {canonicalize_name(Requirement(dependency).name) for dependency in project.get("dependencies", [])}
    names = (
        canonicalize_name(Requirement(dependency).name)
        for dependencies in project.get("optional-dependencies", {}).values()
        for dependency in dependencies
    )
    return frozenset(name.replace("-", "_") for name in names if name not in installed)


def bundle_packages(pyproject: Path) -> tuple[list[str], frozenset[str] | None]:
    """Return the packages a bundle registers, and the third-party modules a plain install may lack.

    Only the metapackage registers ``lfx.bundles``. It leaves every provider SDK to extras, so it may
    lack any third-party module (None). Another bundle may lack only the modules its extras provide.
    """
    project = _project(pyproject)
    entry_points = project.get("entry-points", {})
    metapackage = not entry_points.get("langflow.extensions") and bool(entry_points.get("lfx.bundles"))
    values = entry_points.get("lfx.bundles" if metapackage else "langflow.extensions", {}).values()
    packages = sorted({value.split(":", 1)[0] for value in values})
    if not packages:
        msg = f"{pyproject}: registers no package under langflow.extensions or lfx.bundles"
        raise SystemExit(msg)
    return packages, None if metapackage else _extra_modules(project)


def _is_missing_optional_sdk(error: BaseException, packages: Iterable[str], optional: frozenset[str] | None) -> bool:
    """Tell a provider SDK the install left out from an lfx gap or a module missing from the bundle."""
    if not isinstance(error, ModuleNotFoundError) or not error.name:
        return False
    top_level = error.name.split(".")[0]
    if top_level in {"lfx", *(package.split(".")[0] for package in packages)}:
        return False
    if optional is None:
        return True
    # A missing submodule means the extra is installed but older, which a fresh install would hit too.
    return error.name == top_level and top_level in optional


def _module_names(package_name: str) -> list[str]:
    package = importlib.import_module(package_name)
    walked = pkgutil.walk_packages(package.__path__, prefix=f"{package_name}.", onerror=lambda _name: None)
    return [package_name, *(info.name for info in walked)]


def import_failures(packages: list[str], *, optional: frozenset[str] | None) -> tuple[list[str], list[str]]:
    """Import every module of the packages; return the failures and the modules skipped for a missing SDK.

    ``optional`` names the third-party modules the install may lack; None means any of them.
    """
    failures: list[str] = []
    skipped: list[str] = []

    def record(name: str, error: Exception) -> None:
        target = skipped if _is_missing_optional_sdk(error, packages, optional) else failures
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
    packages, optional = bundle_packages(bundle_dir / "pyproject.toml")
    failures, skipped = import_failures(packages, optional=optional)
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
