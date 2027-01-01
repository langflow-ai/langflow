#!/usr/bin/env python3
# ruff: noqa: EM101, EM102, PERF401, PIE810, PLR2004, S603, S607, TC003, TRY003, TRY300
"""Plan, validate, restamp, publish, and verify Langflow bundle releases.

The bundle packages have their own versions, but their release metadata spans
each bundle's pyproject/manifest, Langflow's dependency floors, and uv.lock.
This module keeps those fields on one source-of-truth plan and makes PyPI
retries content-aware: an existing version is reused only when its wheel
content matches the artifact built by the current run.
"""

from __future__ import annotations

import argparse
import email
import hashlib
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, Protocol

import tomllib

BASE_DIR = Path(__file__).resolve().parents[2]
BUNDLES_DIR = BASE_DIR / "src" / "bundles"
ROOT_PYPROJECT = BASE_DIR / "pyproject.toml"
LFX_PYPROJECT = BASE_DIR / "src" / "lfx" / "pyproject.toml"
LOCK_FILE = BASE_DIR / "uv.lock"
PYPI_BASE_URL = "https://pypi.org/pypi"
REPRODUCIBLE_HATCHLING_REQUIREMENT = "hatchling==1.31.0"

_VERSION_RE = re.compile(
    r"^(?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)"
    r"(?:(?P<pre>a|b|rc)(?P<pre_n>\d+)|\.dev(?P<dev_n>\d+))?$"
)
_REQUIREMENT_RE = re.compile(r"^(?P<name>[A-Za-z0-9_.-]+)(?:\[[^]]+\])?(?P<spec>.*)$")


class PlanError(RuntimeError):
    """Raised when a bundle release plan is unsafe or inconsistent."""


class IndexClient(Protocol):
    """Minimal package-index interface used by production and tests."""

    def get_latest_version(self, package: str) -> str | None:
        """Return the public index's latest version, or None when the package is absent."""

    def get_versions(self, package: str) -> tuple[str, ...]:
        """Return every installable (non-yanked) public version, or () when the package is absent."""

    def get_release(self, package: str, version: str) -> dict[str, Any] | None:
        """Return release JSON, or None when the package/version is absent."""

    def download(self, url: str) -> bytes:
        """Download one artifact."""


@dataclass(frozen=True)
class BundleInfo:
    """Repository metadata for one bundle distribution."""

    directory: str
    name: str
    version: str
    pyproject: Path
    manifest_paths: tuple[Path, ...]
    lfx_requirement: str


@dataclass(frozen=True)
class BundleChange:
    """One bundle's entry in a repository-change release plan."""

    directory: str
    name: str
    base_version: str | None
    version: str
    source_changed: bool
    version_changed: bool
    changed_files: tuple[str, ...]
    errors: tuple[str, ...]


@dataclass(frozen=True)
class WheelArtifact:
    """Identity and reproducible-content fingerprint for a built wheel."""

    path: Path
    package: str
    version: str
    filename: str
    sha256: str
    content_digest: str
    lfx_floor: str | None = None
    lfx_range: str | None = None


@dataclass(frozen=True)
class ArtifactObservation:
    """Comparison between one local wheel and the public package index."""

    package: str
    version: str
    filename: str
    sha256: str
    content_digest: str
    state: str
    action: str
    observed_digests: tuple[str, ...]
    remediation: str


@dataclass(frozen=True)
class PublishResult:
    """Result returned by the publisher callback."""

    returncode: int
    output: str


@dataclass(frozen=True)
class VersionTarget:
    """Ephemeral version target used while building a release candidate."""

    package: str
    source_version: str
    build_version: str
    action: str
    lfx_range: str


class PyPIClient:
    """urllib-backed public PyPI client."""

    def __init__(self, base_url: str = PYPI_BASE_URL, timeout: int = 30) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def _get_project(self, package: str) -> dict[str, Any] | None:
        url = f"{self.base_url}/{canonicalize_name(package)}/json"
        try:
            with urllib.request.urlopen(url, timeout=self.timeout) as response:  # noqa: S310
                return json.load(response)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise PlanError(f"{package}: public index returned HTTP {exc.code} for {url}") from exc
        except urllib.error.URLError as exc:
            raise PlanError(f"{package}: unable to query public index {url}: {exc.reason}") from exc

    def get_latest_version(self, package: str) -> str | None:
        payload = self._get_project(package)
        return None if payload is None else str(payload["info"]["version"])

    def get_versions(self, package: str) -> tuple[str, ...]:
        payload = self._get_project(package)
        if payload is None:
            return ()
        return tuple(
            version
            for version, files in payload.get("releases", {}).items()
            if any(not item.get("yanked", False) for item in files)
        )

    def get_release(self, package: str, version: str) -> dict[str, Any] | None:
        url = f"{self.base_url}/{canonicalize_name(package)}/{version}/json"
        try:
            with urllib.request.urlopen(url, timeout=self.timeout) as response:  # noqa: S310
                return json.load(response)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise PlanError(f"{package} {version}: public index returned HTTP {exc.code} for {url}") from exc
        except urllib.error.URLError as exc:
            raise PlanError(f"{package} {version}: unable to query public index {url}: {exc.reason}") from exc

    def download(self, url: str) -> bytes:
        try:
            with urllib.request.urlopen(url, timeout=self.timeout) as response:  # noqa: S310
                return response.read()
        except urllib.error.URLError as exc:
            raise PlanError(f"Unable to download public artifact {url}: {exc.reason}") from exc


def canonicalize_name(name: str) -> str:
    """Return a PEP 503-style normalized distribution name."""
    return re.sub(r"[-_.]+", "-", name).lower()


def parse_version(version: str) -> tuple[int, int, int, int, int]:
    """Parse the repository's supported PEP 440 release forms into a sortable key."""
    match = _VERSION_RE.fullmatch(version)
    if not match:
        raise PlanError(f"Unsupported version {version!r}; expected X.Y.Z, X.Y.Z.devN, X.Y.ZaN, X.Y.ZbN, or X.Y.ZrcN")
    release = (int(match["major"]), int(match["minor"]), int(match["patch"]))
    if match["dev_n"] is not None:
        phase = (-4, int(match["dev_n"]))
    elif match["pre"] is not None:
        phase_order = {"a": -3, "b": -2, "rc": -1}
        phase = (phase_order[match["pre"]], int(match["pre_n"]))
    else:
        phase = (0, 0)
    return (*release, *phase)


def _version_key(value: str) -> tuple[int, int, int, int, int]:
    """Parse a version, also accepting PEP 440 shorthand bounds such as ``<2`` or ``<1.13``."""
    if re.fullmatch(r"\d+", value):
        value += ".0.0"
    elif re.fullmatch(r"\d+\.\d+", value):
        value += ".0"
    return parse_version(value)


def _lfx_specifiers(requirements: Iterable[str]) -> tuple[str, ...]:
    """Return the unconditional lfx specifiers among a distribution's Requires-Dist entries."""
    specifiers: list[str] = []
    for entry in requirements:
        requirement, _, marker = str(entry).partition(";")
        name, specifier = _requirement_parts(requirement)
        if name == "lfx" and not marker.strip():
            specifiers.append(specifier.strip("()"))
    return tuple(specifiers)


def _lfx_series_admission(specifier: str, lfx_version: str) -> bool | None:
    """Whether ``specifier`` admits any lfx in ``lfx_version``'s minor series, or ``None`` if it cannot tell.

    ``False`` means a comparable bound or exact pin excludes the series. ``None`` means some clause
    cannot confirm admission (a same-series ``==`` pin, ``~=``, ``!=``, an unparsable version) or bare ``lfx``.
    """
    major, minor, _, _, _ = parse_version(lfx_version)
    series_start = parse_version(f"{major}.{minor}.0.dev0")
    series_end = parse_version(f"{major}.{minor + 1}.0.dev0")
    clauses = [clause for clause in specifier.split(",") if clause]
    known = bool(clauses)
    for clause in clauses:
        match = re.fullmatch(r"(?P<op>==|>=|<=|>|<)(?P<bound>.+)", clause)
        if match is None:
            known = False
            continue
        try:
            bound = _version_key(match["bound"])
        except PlanError:
            known = False
            continue
        op = match["op"]
        if op == "==":
            if not series_start <= bound < series_end:
                return False
            known = False
            continue
        if op == "<" and bound[3:] == (0, 0):
            # PEP 440: <V excludes V's own pre-releases unless V is one, so installers read <1.15.0 as
            # <1.15.0.dev0 and no 1.15 nightly or RC satisfies it.
            bound = (*bound[:3], -4, 0)
        if (
            (op in {">=", ">"} and bound >= series_end)
            or (op == "<" and bound <= series_start)
            or (op == "<=" and bound < series_start)
        ):
            return False
    return True if known else None


def _admits_lfx_series(specifier: str, lfx_version: str) -> bool:
    """Whether ``specifier`` may admit lfx in ``lfx_version``'s minor series.

    A range this check cannot evaluate counts as admitting, so a guard that blocks on admission fails closed.
    """
    return _lfx_series_admission(specifier, lfx_version) is not False


def _newer_public_versions(package: str, version: str, latest: str, client: IndexClient) -> list[str]:
    source = parse_version(version)
    newer = {latest}
    for candidate in client.get_versions(package):
        try:
            if parse_version(candidate) > source:
                newer.add(candidate)
        except PlanError:
            continue  # Forms this plan never publishes (e.g. post releases) cannot be ordered against it.
    return sorted(newer, key=parse_version, reverse=True)


def _ensure_not_behind_public_latest(package: str, version: str, lfx_version: str | None, client: IndexClient) -> None:
    """Reject a source version that a newer public release could shadow for the same lfx line.

    Release lines publish a bundle from separate version ranges (for example 0.2.x beside lfx 1.12 and
    0.3.x beside lfx 1.13). A newer release whose lfx range excludes this build's lfx minor series can
    never resolve beside it, so only releases that admit that series, or whose lfx range is unknown,
    block the build.
    """
    latest = client.get_latest_version(package)
    if latest is None or parse_version(version) >= parse_version(latest):
        return
    for newer in _newer_public_versions(package, version, latest, client):
        release = client.get_release(package, newer)
        specifiers = _lfx_specifiers(((release or {}).get("info") or {}).get("requires_dist") or ())
        if lfx_version is not None and specifiers and not all(_admits_lfx_series(s, lfx_version) for s in specifiers):
            continue
        observed = ", ".join(f"lfx{specifier}" for specifier in specifiers) or "lfx range unknown"
        raise PlanError(
            f"{package} {version}: source version trails public version {newer} ({observed}), which this "
            f"lfx release line can install; bump {package} above {newer} before building so dependency "
            "resolution cannot prefer a newer release"
        )


def _ensure_reusable_for_lfx_line(package: str, version: str, release: dict[str, Any], lfx_version: str) -> None:
    """Reject reusing a public release that another lfx line published under the same version.

    Each lfx minor line owns its own bundle minor. A version the other line already published carries
    that line's lfx floor, so reusing it would pin this release to a bundle it cannot install. Reuse
    needs every lfx requirement to provably admit this build's series; anything this check cannot
    evaluate blocks the build so it fails closed.
    """
    specifiers = _lfx_specifiers((release.get("info") or {}).get("requires_dist") or ())
    admissions = [_lfx_series_admission(specifier, lfx_version) for specifier in specifiers]
    if admissions and all(admission is True for admission in admissions):
        return
    observed = ", ".join(f"lfx{specifier}" for specifier in specifiers) or "lfx range unknown"
    verdict = "which excludes" if False in admissions else "which this check cannot confirm admits"
    raise PlanError(
        f"{package} {version}: already published for {observed}, {verdict} lfx {lfx_version}; bump "
        f"{package} to an unpublished version in this lfx line's bundle minor before building"
    )


def _release_lfx_line(release: dict[str, Any]) -> tuple[int, int] | None:
    """Return the lfx minor line a public release was built for, read from its lfx floor or exact pin."""
    for specifier in _lfx_specifiers((release.get("info") or {}).get("requires_dist") or ()):
        for clause in specifier.split(","):
            match = re.fullmatch(r"(?:>=|==)\s*(?P<bound>\S+)", clause.strip())
            if match is None:
                continue
            try:
                major, minor, _, _, _ = _version_key(match["bound"])
            except PlanError:
                continue
            return major, minor
    return None


def _public_release_lines(package: str, client: IndexClient) -> list[tuple[str, tuple[int, int] | None]]:
    """Pair each orderable public release of ``package``, oldest first, with the lfx line that published it."""
    lines: list[tuple[str, tuple[int, int] | None]] = []
    for version in client.get_versions(package):
        try:
            parse_version(version)
        except PlanError:
            continue  # Forms this plan never publishes (e.g. post releases) cannot be ordered against it.
        release = client.get_release(package, version)
        if release is not None:
            lines.append((version, _release_lfx_line(release)))
    return sorted(lines, key=lambda item: parse_version(item[0]))


def _ensure_new_version_fits_lfx_line(
    package: str, version: str, lfx_range: str, lfx_version: str, client: IndexClient
) -> None:
    """Reject a bundle version, not yet public, that would share or shadow another lfx line's bundle minor.

    Each lfx minor line publishes a bundle from its own minor, above every minor an older line has used:
    with 0.3.x beside lfx 1.13, the lfx 1.14 line starts at 0.4.0. Lines that share a minor race for
    patch numbers, as when an lfx 1.14 nightly published the lfx-google 0.3.4 that the lfx 1.13 release
    had planned to ship. A final release from an older line must also stay below each newer line's
    newest final release that its lfx range admits, or that line's installs resolve the older build.
    Public versions keep their numbers; only versions about to be published are checked, and a release at
    or above this bundle minor whose lfx line cannot be read blocks the build so it fails closed.
    """
    line = _version_key(lfx_version)[:2]
    bundle_minor = parse_version(version)[:2]
    releases = _public_release_lines(package, client)
    at_or_above = [(public, published) for public, published in releases if parse_version(public)[:2] >= bundle_minor]
    unknown = [public for public, published in at_or_above if published is None]
    if unknown:
        raise PlanError(
            f"{package} {version}: cannot tell which lfx line published {', '.join(unknown)}; confirm their lfx "
            "requirements before publishing a new version"
        )
    sharing = [(public, published) for public, published in at_or_above if published is not None and published < line]
    if sharing:
        top = max(parse_version(public)[:2] for public, _ in sharing)
        observed = ", ".join(f"{public} for lfx {published[0]}.{published[1]}" for public, published in sharing)
        raise PlanError(
            f"{package} {version}: bundle minor {bundle_minor[0]}.{bundle_minor[1]} is not above older lfx lines' "
            f"releases ({observed}); bump {package} to {top[0]}.{top[1] + 1}.0 or later so lfx "
            f"{line[0]}.{line[1]} publishes from its own bundle minor"
        )
    if parse_version(version)[3] != 0:
        return  # Installers skip pre-releases unless asked, so only a final version can shadow a newer line.
    for newer in sorted({published for _, published in releases if published is not None and published > line}):
        finals = [public for public, published in releases if published == newer and parse_version(public)[3] == 0]
        if not finals or parse_version(finals[-1]) >= parse_version(version):
            continue
        if _admits_lfx_series(lfx_range, f"{newer[0]}.{newer[1]}.0"):
            raise PlanError(
                f"{package} {version}: lfx{lfx_range} admits lfx {newer[0]}.{newer[1]}, whose newest {package} is "
                f"{finals[-1]}, so this release would replace that line's build; first move {package} on the lfx "
                f"{newer[0]}.{newer[1]} line to a bundle minor above {bundle_minor[0]}.{bundle_minor[1]} and "
                "publish it"
            )


def check_plan_against_index(
    plan: Sequence[BundleChange], client: IndexClient, *, base_dir: Path = BASE_DIR
) -> tuple[BundleChange, ...]:
    """Add public-index errors for the bundle versions a repository change introduces."""
    if not any(entry.version_changed for entry in plan):
        return tuple(plan)
    bundles = _discover_bundles(base_dir)
    lfx_version = str(_read_toml(base_dir / "src" / "lfx" / "pyproject.toml")["project"]["version"])
    checked: list[BundleChange] = []
    for entry in plan:
        if not entry.version_changed:
            checked.append(entry)
            continue
        lfx_range = _requirement_parts(bundles[entry.directory].lfx_requirement)[1]
        try:
            release = client.get_release(entry.name, entry.version)
            if release is None:
                _ensure_new_version_fits_lfx_line(entry.name, entry.version, lfx_range, lfx_version, client)
            else:
                _ensure_reusable_for_lfx_line(entry.name, entry.version, release, lfx_version)
        except PlanError as exc:
            checked.append(replace(entry, errors=(*entry.errors, str(exc))))
        else:
            checked.append(entry)
    return tuple(checked)


def ensure_unpublished_bundles_fit_lfx_line(
    lfx_version: str, client: IndexClient, *, base_dir: Path = BASE_DIR
) -> None:
    """Validate published reuse and new bundle versions against the nightly's lfx line."""
    errors: list[str] = []
    for bundle in _discover_bundles(base_dir).values():
        try:
            release = client.get_release(bundle.name, bundle.version)
            if release is None:
                lfx_range = _requirement_parts(bundle.lfx_requirement)[1]
                _ensure_new_version_fits_lfx_line(bundle.name, bundle.version, lfx_range, lfx_version, client)
            else:
                _ensure_reusable_for_lfx_line(bundle.name, bundle.version, release, lfx_version)
        except PlanError as exc:
            errors.append(str(exc))
    if errors:
        raise PlanError("Bundle versions conflict with the nightly lfx line:\n" + "\n".join(errors))


def bump_version(version: str, bump: str = "patch", prerelease: str | None = None) -> str:
    """Increment a stable release component and optionally append a prerelease label."""
    major, minor, patch, _, _ = parse_version(version)
    if bump == "major":
        major, minor, patch = major + 1, 0, 0
    elif bump == "minor":
        minor, patch = minor + 1, 0
    elif bump == "patch":
        patch += 1
    else:
        raise PlanError(f"Unsupported bump {bump!r}; choose patch, minor, or major")
    suffix = prerelease or ""
    if suffix and not re.fullmatch(r"(?:a|b|rc)\d+|\.dev\d+", suffix):
        raise PlanError(f"Unsupported prerelease label {suffix!r}; expected rcN, aN, bN, or .devN")
    return f"{major}.{minor}.{patch}{suffix}"


def restamp_version(version: str, prerelease: str) -> str:
    """Apply a shared prerelease label to a stable source version."""
    major, minor, patch, _, _ = parse_version(version)
    if not re.fullmatch(r"(?:a|b|rc)\d+|\.dev\d+", prerelease):
        raise PlanError(f"Unsupported prerelease label {prerelease!r}")
    return f"{major}.{minor}.{patch}{prerelease}"


def _read_toml(path: Path) -> dict[str, Any]:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def _requirement_parts(requirement: str) -> tuple[str, str]:
    match = _REQUIREMENT_RE.match(requirement.strip())
    if not match:
        return "", ""
    return canonicalize_name(match["name"]), match["spec"].replace(" ", "")


def _project_version(content: str, source: str) -> str:
    data = tomllib.loads(content)
    try:
        version = str(data["project"]["version"])
    except KeyError as exc:
        raise PlanError(f"{source}: missing [project].version") from exc
    parse_version(version)
    return version


def _lfx_floor_spec(version: str) -> str:
    major, minor, _, _, _ = parse_version(version)
    return f">={major}.{minor}.0.dev0,<{major + 1}.0.0"


def _discover_bundles(base_dir: Path = BASE_DIR) -> dict[str, BundleInfo]:
    bundles: dict[str, BundleInfo] = {}
    bundles_dir = base_dir / "src" / "bundles"
    for pyproject in sorted(bundles_dir.glob("*/pyproject.toml")):
        data = _read_toml(pyproject)
        project = data["project"]
        name = canonicalize_name(str(project["name"]))
        version = str(project["version"])
        parse_version(version)
        lfx_requirements = [
            requirement
            for requirement in project.get("dependencies", [])
            if _requirement_parts(str(requirement))[0] == "lfx"
        ]
        if len(lfx_requirements) != 1:
            raise PlanError(f"{name} {version}: expected exactly one runtime lfx requirement, found {lfx_requirements}")
        manifests = tuple(sorted(pyproject.parent.glob("src/*/extension.json")))
        bundles[pyproject.parent.name] = BundleInfo(
            directory=pyproject.parent.name,
            name=name,
            version=version,
            pyproject=pyproject,
            manifest_paths=manifests,
            lfx_requirement=str(lfx_requirements[0]),
        )
    return bundles


def _git_output(args: Sequence[str], base_dir: Path = BASE_DIR) -> str:
    completed = subprocess.run(["git", *args], cwd=base_dir, check=False, capture_output=True, text=True)
    if completed.returncode:
        detail = completed.stderr.strip() or completed.stdout.strip()
        raise PlanError(f"git {' '.join(args)} failed: {detail}")
    return completed.stdout


def changed_files(base_ref: str, head_ref: str | None = None, base_dir: Path = BASE_DIR) -> tuple[str, ...]:
    """List files changed from a merge base to HEAD or the current working tree."""
    comparison = f"{base_ref}...{head_ref}" if head_ref else base_ref
    return tuple(line for line in _git_output(["diff", "--name-only", comparison, "--"], base_dir).splitlines() if line)


def _git_file(ref: str, path: str, base_dir: Path = BASE_DIR) -> str | None:
    completed = subprocess.run(
        ["git", "show", f"{ref}:{path}"], cwd=base_dir, check=False, capture_output=True, text=True
    )
    if completed.returncode:
        return None
    return completed.stdout


def _release_relevant(path: str, bundle_dir: str) -> bool:
    prefix = f"src/bundles/{bundle_dir}/"
    if not path.startswith(prefix):
        return False
    relative = path.removeprefix(prefix)
    return relative == "pyproject.toml" or relative.startswith("src/")


def _pyproject_release_relevant(base_content: str | None, current_content: str) -> bool:
    """Treat the one-time reproducible Hatchling pin as build-only metadata."""
    if base_content is None:
        return True
    base_data = tomllib.loads(base_content)
    current_data = tomllib.loads(current_content)
    base_build = base_data.get("build-system")
    current_build = current_data.get("build-system")
    if not isinstance(base_build, dict) or not isinstance(current_build, dict):
        return True
    if (
        base_build.get("build-backend") != "hatchling.build"
        or current_build.get("build-backend") != "hatchling.build"
        or base_build.get("requires") != ["hatchling"]
        or current_build.get("requires") != [REPRODUCIBLE_HATCHLING_REQUIREMENT]
    ):
        return True

    normalized_base = dict(base_data)
    normalized_base["build-system"] = {**base_build, "requires": [REPRODUCIBLE_HATCHLING_REQUIREMENT]}
    return normalized_base != current_data


def _root_requirements(bundle_name: str, base_dir: Path = BASE_DIR) -> tuple[str, ...]:
    data = _read_toml(base_dir / "pyproject.toml")
    project = data["project"]
    requirements: list[str] = []
    for requirement in project.get("dependencies", []):
        if _requirement_parts(str(requirement))[0] == bundle_name:
            requirements.append(str(requirement))
    for optional_requirements in project.get("optional-dependencies", {}).values():
        for requirement in optional_requirements:
            if _requirement_parts(str(requirement))[0] == bundle_name:
                requirements.append(str(requirement))
    return tuple(requirements)


def _minimum_and_upper(specifier: str) -> tuple[str | None, str | None]:
    minimum = None
    upper = None
    for part in specifier.split(","):
        if part.startswith(">="):
            minimum = part[2:]
        elif part.startswith("<"):
            upper = part[1:]
    return minimum, upper


def _lfx_range_is_compatible(specifier: str, lfx_version: str) -> bool:
    """Accept the generated range or a bounded, installable tightening of it."""
    minimum, upper = _minimum_and_upper(specifier)
    if not minimum or not upper or specifier != f">={minimum},<{upper}":
        return False
    generated_minimum, generated_upper = _minimum_and_upper(_lfx_floor_spec(lfx_version))
    if generated_minimum is None or generated_upper is None:
        return False

    try:
        return _version_key(generated_minimum) <= _version_key(minimum) <= _version_key(lfx_version) and _version_key(
            lfx_version
        ) < _version_key(upper) <= _version_key(generated_upper)
    except PlanError:
        return False


def _lock_version(bundle_name: str, base_dir: Path = BASE_DIR) -> str | None:
    lock_data = _read_toml(base_dir / "uv.lock")
    for package in lock_data.get("package", []):
        if canonicalize_name(str(package.get("name", ""))) == bundle_name:
            return str(package.get("version"))
    return None


def _manifest_errors(bundle: BundleInfo, base_dir: Path = BASE_DIR) -> list[str]:
    errors: list[str] = []
    for manifest_path in bundle.manifest_paths:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        observed = str(manifest.get("version", ""))
        if observed != bundle.version:
            relative = manifest_path.relative_to(base_dir)
            errors.append(
                f"{bundle.name} {bundle.version}: {relative} declares version {observed!r}; "
                f"set it to {bundle.version!r}"
            )
    return errors


def _metadata_errors(bundle: BundleInfo, base_dir: Path = BASE_DIR) -> list[str]:
    errors = _manifest_errors(bundle, base_dir)
    lfx_version = str(_read_toml(base_dir / "src" / "lfx" / "pyproject.toml")["project"]["version"])
    expected_lfx = _lfx_floor_spec(lfx_version)
    _, observed_lfx = _requirement_parts(bundle.lfx_requirement)
    if not _lfx_range_is_compatible(observed_lfx, lfx_version):
        errors.append(
            f"{bundle.name} {bundle.version}: expected lfx range compatible with {expected_lfx} "
            f"and lfx {lfx_version}, observed {observed_lfx or '<none>'}; "
            "run bundle_release_plan.py update"
        )

    root_requirements = _root_requirements(bundle.name, base_dir)
    if not root_requirements:
        errors.append(
            f"{bundle.name} {bundle.version}: no Langflow dependency range found in pyproject.toml; "
            f"add {bundle.name}>={bundle.version},<{parse_version(bundle.version)[0] + 1}.0.0"
        )
    for requirement in root_requirements:
        _, specifier = _requirement_parts(requirement)
        minimum, upper = _minimum_and_upper(specifier)
        if minimum != bundle.version or upper is None:
            errors.append(
                f"{bundle.name} {bundle.version}: expected a bounded Langflow floor >={bundle.version} in "
                f"{requirement!r}, observed {specifier or '<none>'}; run bundle_release_plan.py update"
            )

    locked = _lock_version(bundle.name, base_dir)
    if locked != bundle.version:
        errors.append(
            f"{bundle.name} {bundle.version}: uv.lock contains {locked or '<missing>'}; "
            "run bundle_release_plan.py update "
            "to regenerate the lockfile"
        )
    return errors


def build_change_plan(
    base_ref: str,
    head_ref: str | None = None,
    *,
    base_dir: Path = BASE_DIR,
    files: Iterable[str] | None = None,
) -> tuple[BundleChange, ...]:
    """Build and validate the affected-bundle plan for repository changes."""
    bundles = _discover_bundles(base_dir)
    changed = tuple(files) if files is not None else changed_files(base_ref, head_ref, base_dir)
    touched_dirs = {
        parts[2] for path in changed if len(parts := Path(path).parts) >= 4 and parts[:2] == ("src", "bundles")
    }
    plan: list[BundleChange] = []
    for directory in sorted(touched_dirs):
        bundle = bundles.get(directory)
        if bundle is None:
            raise PlanError(
                f"src/bundles/{directory}: changed bundle has no pyproject.toml; add package metadata before release"
            )
        bundle_files = tuple(path for path in changed if path.startswith(f"src/bundles/{directory}/"))
        relative_pyproject = str(bundle.pyproject.relative_to(base_dir))
        base_content = _git_file(base_ref, relative_pyproject, base_dir)
        source_changed = any(
            _release_relevant(path, directory)
            and (
                path != relative_pyproject
                or _pyproject_release_relevant(base_content, bundle.pyproject.read_text(encoding="utf-8"))
            )
            for path in bundle_files
        )
        base_version = _project_version(base_content, f"{base_ref}:{relative_pyproject}") if base_content else None
        version_changed = base_version != bundle.version
        if not source_changed and not version_changed:
            continue

        errors: list[str] = []
        if source_changed and base_version == bundle.version:
            errors.append(
                f"{bundle.name}: releasable source changed but version remains {bundle.version}; run "
                f"python scripts/ci/bundle_release_plan.py update --base-ref {base_ref}"
            )
        if (
            base_version is not None
            and version_changed
            and parse_version(bundle.version) <= parse_version(base_version)
        ):
            errors.append(
                f"{bundle.name}: version must increase from {base_version}, "
                f"observed {bundle.version}; choose a newer version"
            )
        if version_changed or base_version is None:
            errors.extend(_metadata_errors(bundle, base_dir))
        plan.append(
            BundleChange(
                directory=directory,
                name=bundle.name,
                base_version=base_version,
                version=bundle.version,
                source_changed=source_changed,
                version_changed=version_changed,
                changed_files=bundle_files,
                errors=tuple(errors),
            )
        )
    return tuple(plan)


def _replace_project_version(content: str, version: str) -> str:
    updated, count = re.subn(r'(?m)^version = "[^"]+"', f'version = "{version}"', content, count=1)
    if count != 1:
        raise PlanError("Unable to locate [project].version")
    return updated


def _replace_bundle_floor(content: str, bundle_name: str, version: str) -> str:
    pattern = re.compile(rf'("{re.escape(bundle_name)}(?:\[[^]"]+\])?>=)([^,<";\s]+)(,<[^";]+)(")')
    updated, count = pattern.subn(rf"\g<1>{version}\g<3>\g<4>", content)
    if count == 0:
        raise PlanError(
            f"{bundle_name} {version}: could not update a bounded >= dependency in pyproject.toml; add one explicitly"
        )
    return updated


def prepare_lfx_bundle_extras(*, base_dir: Path = BASE_DIR) -> None:
    """Allow preview bundles only when building a preview LFX wheel."""
    manifest = base_dir / "src" / "lfx" / "pyproject.toml"
    content = manifest.read_text(encoding="utf-8")
    project = tomllib.loads(content)["project"]
    if parse_version(project["version"])[3] == 0:
        return

    for extra in ("cassandra", "toolguard", "bundles"):
        (requirement,) = project["optional-dependencies"][extra]
        name, specifier = _requirement_parts(requirement)
        floor = specifier.removeprefix(">=").split(",", 1)[0]
        content = _replace_bundle_floor(content, name, restamp_version(floor, ".dev0"))
    manifest.write_text(content, encoding="utf-8")


def _toml_string_spans(content: str) -> Iterable[tuple[int, int]]:
    """Yield TOML string spans while ignoring quoted text in comments."""
    index = 0
    while index < len(content):
        if content[index] == "#":
            newline = content.find("\n", index)
            index = len(content) if newline == -1 else newline + 1
            continue
        if content[index] not in {'"', "'"}:
            index += 1
            continue

        start = index
        quote = content[index]
        delimiter = quote * 3 if content.startswith(quote * 3, index) else quote
        index += len(delimiter)
        while index < len(content):
            if delimiter == '"""' and content[index] == "\\":
                index += 2
                continue
            if content.startswith(delimiter, index):
                index += len(delimiter)
                yield start, index
                break
            if len(delimiter) == 1 and content[index] in "\r\n":
                break
            index += 1


def _restamped_lfx_requirement(requirement: str, expected: str) -> str:
    marker_match = re.search(r"\s*;", requirement)
    if marker_match:
        requirement_without_marker = requirement[: marker_match.start()]
        marker = requirement[marker_match.start() :]
    else:
        requirement_without_marker = requirement
        marker = ""
    match = re.fullmatch(
        r"(?P<name>[A-Za-z0-9_.-]+)(?P<extras>\[[^]]+\])?(?P<spacing>\s*)(?P<specifier>.*)",
        requirement_without_marker,
    )
    if (
        match is None
        or canonicalize_name(match["name"]) != "lfx"
        or not match["specifier"].strip().startswith(("<", ">", "=", "!", "~"))
    ):
        raise PlanError(f"Unsupported bundle runtime lfx requirement {requirement!r}")
    extras = match["extras"] or ""
    return f"{match['name']}{extras}{match['spacing']}{expected}{marker}"


def _replace_lfx_floor(content: str, lfx_version: str, *, exact: bool = False, pin: bool = False) -> str:
    major = parse_version(lfx_version)[0]
    expected = f">={lfx_version},<{major + 1}.0.0" if exact else _lfx_floor_spec(lfx_version)
    if pin:
        expected = f"=={lfx_version}"
    data = tomllib.loads(content)
    project = data.get("project", {})
    dependencies = project.get("dependencies", [])
    requirements = [
        (index, requirement)
        for index, requirement in enumerate(dependencies)
        if isinstance(requirement, str) and _requirement_parts(requirement)[0] == "lfx"
    ]
    if len(requirements) != 1:
        raise PlanError(f"Expected exactly one bundle runtime lfx requirement, found {requirements}")
    dependency_index, observed = requirements[0]
    observed_specifier = _requirement_parts(observed)[1]
    replacement = (
        observed
        if not exact and not pin and _lfx_range_is_compatible(observed_specifier, lfx_version)
        else _restamped_lfx_requirement(observed, expected)
    )

    expected_dependencies = list(dependencies)
    expected_dependencies[dependency_index] = replacement
    expected_project = dict(project)
    expected_project["dependencies"] = expected_dependencies
    expected_data = dict(data)
    expected_data["project"] = expected_project

    candidates: list[str] = []
    for start, end in _toml_string_spans(content):
        token = content[start:end]
        try:
            value = tomllib.loads(f"value = {token}")["value"]
        except tomllib.TOMLDecodeError:
            continue
        if value != observed:
            continue
        candidate = f"{content[:start]}{json.dumps(replacement, ensure_ascii=False)}{content[end:]}"
        if tomllib.loads(candidate) == expected_data:
            candidates.append(candidate)
    if len(candidates) != 1:
        raise PlanError(
            "Unable to unambiguously locate the parsed [project].dependencies lfx requirement; "
            f"found {len(candidates)} matching source elements"
        )
    return candidates[0]


def _replace_manifest_version(content: str, version: str) -> str:
    updated, count = re.subn(r'("version"\s*:\s*")[^"]+(")', rf"\g<1>{version}\g<2>", content, count=1)
    if count != 1:
        raise PlanError("Unable to locate extension.json version")
    return updated


def update_changed_bundles(
    base_ref: str,
    *,
    bump: str = "patch",
    prerelease: str | None = None,
    explicit_versions: dict[str, str] | None = None,
    run_lock: Callable[[], None] | None = None,
    base_dir: Path = BASE_DIR,
) -> tuple[BundleChange, ...]:
    """Update all metadata for changed bundles and regenerate uv.lock as one operation."""
    explicit_versions = {canonicalize_name(name): version for name, version in (explicit_versions or {}).items()}
    initial_plan = build_change_plan(base_ref, base_dir=base_dir)
    affected = [entry for entry in initial_plan if entry.source_changed or entry.version_changed]
    if not affected:
        return ()
    bundles = _discover_bundles(base_dir)
    root_path = base_dir / "pyproject.toml"
    lfx_version = str(_read_toml(base_dir / "src" / "lfx" / "pyproject.toml")["project"]["version"])
    paths = {root_path, base_dir / "uv.lock"}
    for entry in affected:
        bundle = bundles[entry.directory]
        paths.add(bundle.pyproject)
        paths.update(bundle.manifest_paths)
    originals = {path: path.read_text(encoding="utf-8") for path in paths if path.exists()}

    try:
        root_content = originals[root_path]
        for entry in affected:
            bundle = bundles[entry.directory]
            if entry.name in explicit_versions:
                target_version = explicit_versions[entry.name]
                parse_version(target_version)
            elif entry.base_version is not None and parse_version(bundle.version) > parse_version(entry.base_version):
                target_version = bundle.version
            else:
                target_version = bump_version(entry.base_version or bundle.version, bump, prerelease)
            bundle_content = _replace_project_version(originals[bundle.pyproject], target_version)
            bundle_content = _replace_lfx_floor(bundle_content, lfx_version)
            bundle.pyproject.write_text(bundle_content, encoding="utf-8")
            for manifest_path in bundle.manifest_paths:
                manifest_path.write_text(
                    _replace_manifest_version(originals[manifest_path], target_version), encoding="utf-8"
                )
            root_content = _replace_bundle_floor(root_content, bundle.name, target_version)
        root_path.write_text(root_content, encoding="utf-8")
        if run_lock is None:
            completed = subprocess.run(["uv", "lock"], cwd=base_dir, check=False)
            if completed.returncode:
                raise PlanError("uv lock failed; all bundle release-plan edits were rolled back")
        else:
            run_lock()
        final_plan = build_change_plan(base_ref, base_dir=base_dir)
        errors = [error for entry in final_plan for error in entry.errors]
        if errors:
            raise PlanError("Bundle update left an invalid plan:\n" + "\n".join(f"- {error}" for error in errors))
        return final_plan
    except Exception:
        for path, content in originals.items():
            path.write_text(content, encoding="utf-8")
        raise


def restamp_nightly_bundles(lfx_version: str, *, base_dir: Path = BASE_DIR) -> tuple[VersionTarget, ...]:
    """Restamp bundles whose final LFX floor excludes this same-source nightly.

    Keep compatible bundles unchanged. A bundle requiring this nightly's final
    release gets its own .devN version and exact LFX pin, so publishing a
    nightly never weakens or consumes the stable bundle's version. Other release
    floors are refused. The caller refreshes uv.lock after the version chain.
    """
    major, minor, patch, phase, counter = parse_version(lfx_version)
    if phase != -4:
        raise PlanError("Nightly bundle restamping requires an LFX development version")
    final_version = f"{major}.{minor}.{patch}"
    root_path = base_dir / "pyproject.toml"
    root_content = root_path.read_text(encoding="utf-8")
    updates: dict[Path, str] = {}
    targets: list[VersionTarget] = []
    for bundle in _discover_bundles(base_dir).values():
        _, specifier = _requirement_parts(bundle.lfx_requirement)
        if specifier == f"=={lfx_version}" or _lfx_range_is_compatible(specifier, lfx_version):
            continue
        minimum, _ = _minimum_and_upper(specifier)
        if minimum != final_version or not _lfx_range_is_compatible(specifier, final_version):
            raise PlanError(f"{bundle.name}: cannot restamp {bundle.lfx_requirement!r} for LFX {lfx_version}")
        target_version = restamp_version(bundle.version, f".dev{counter}")
        content = _replace_project_version(bundle.pyproject.read_text(encoding="utf-8"), target_version)
        # An older RC sorts after every devN. A >= nightly floor would still
        # admit that incompatible RC, so require the runtime built from this tag.
        updates[bundle.pyproject] = _replace_lfx_floor(content, lfx_version, pin=True)
        for path in bundle.manifest_paths:
            updates[path] = _replace_manifest_version(path.read_text(encoding="utf-8"), target_version)
        root_content = _replace_bundle_floor(root_content, bundle.name, target_version)
        targets.append(
            VersionTarget(
                package=bundle.name,
                source_version=bundle.version,
                build_version=target_version,
                action="publish-prerelease",
                lfx_range=f"=={lfx_version}",
            )
        )
    if updates:
        updates[root_path] = root_content
        originals = {path: path.read_text(encoding="utf-8") for path in updates}
        try:
            for path, content in updates.items():
                path.write_text(content, encoding="utf-8")
        except Exception:
            for path, content in originals.items():
                path.write_text(content, encoding="utf-8")
            raise
    return tuple(targets)


def restamp_unpublished_bundles(
    rc_number: int,
    lfx_version: str,
    client: IndexClient,
    *,
    base_dir: Path = BASE_DIR,
) -> tuple[VersionTarget, ...]:
    """Restamp only unpublished stable bundles for a shared release candidate build."""
    if rc_number < 0:
        raise PlanError("RC number must be non-negative")
    parse_version(lfx_version)
    bundles = _discover_bundles(base_dir)
    paths = {path for bundle in bundles.values() for path in (bundle.pyproject, *bundle.manifest_paths)}
    originals = {path: path.read_text(encoding="utf-8") for path in paths}
    targets: list[VersionTarget] = []
    try:
        for bundle in bundles.values():
            _ensure_not_behind_public_latest(bundle.name, bundle.version, lfx_version, client)
            release = client.get_release(bundle.name, bundle.version)
            if release is not None:
                _ensure_reusable_for_lfx_line(bundle.name, bundle.version, release, lfx_version)
                targets.append(
                    VersionTarget(
                        package=bundle.name,
                        source_version=bundle.version,
                        build_version=bundle.version,
                        action="reuse-stable",
                        lfx_range=_requirement_parts(bundle.lfx_requirement)[1],
                    )
                )
                continue
            target_version = restamp_version(bundle.version, f"rc{rc_number}")
            target_range = f">={lfx_version},<{parse_version(lfx_version)[0] + 1}.0.0"
            _ensure_new_version_fits_lfx_line(bundle.name, target_version, target_range, lfx_version, client)
            bundle_content = _replace_project_version(originals[bundle.pyproject], target_version)
            bundle_content = _replace_lfx_floor(bundle_content, lfx_version, exact=True)
            bundle.pyproject.write_text(bundle_content, encoding="utf-8")
            for manifest_path in bundle.manifest_paths:
                manifest_path.write_text(
                    _replace_manifest_version(originals[manifest_path], target_version),
                    encoding="utf-8",
                )
            targets.append(
                VersionTarget(
                    package=bundle.name,
                    source_version=bundle.version,
                    build_version=target_version,
                    action="publish-prerelease",
                    lfx_range=target_range,
                )
            )
        return tuple(sorted(targets, key=lambda item: item.package))
    except Exception:
        for path, content in originals.items():
            path.write_text(content, encoding="utf-8")
        raise


def wheel_content_digest(source: Path | bytes) -> str:
    """Hash semantic wheel payload while ignoring build-tool bookkeeping."""
    if isinstance(source, Path):
        wheel: zipfile.ZipFile[Any] = zipfile.ZipFile(source)
    else:
        import io

        wheel = zipfile.ZipFile(io.BytesIO(source))
    digest = hashlib.sha256()
    with wheel:
        for name in sorted(wheel.namelist()):
            if name.endswith((".dist-info/RECORD", ".dist-info/WHEEL")) or name.endswith("/"):
                continue
            payload = wheel.read(name)
            if name.endswith(".dist-info/METADATA"):
                payload = re.sub(
                    rb"\AMetadata-Version:[^\r\n]*(?:\r?\n)",
                    b"Metadata-Version: normalized\n",
                    payload,
                    count=1,
                )
            digest.update(name.encode())
            digest.update(b"\0")
            digest.update(str(len(payload)).encode())
            digest.update(b"\0")
            digest.update(payload)
    return digest.hexdigest()


def read_wheel(path: Path) -> WheelArtifact:
    """Read package identity and both byte-level and normalized wheel digests."""
    with zipfile.ZipFile(path) as wheel:
        metadata_paths = [name for name in wheel.namelist() if name.endswith(".dist-info/METADATA")]
        if len(metadata_paths) != 1:
            raise PlanError(f"{path}: expected one .dist-info/METADATA file, found {len(metadata_paths)}")
        metadata = email.message_from_bytes(wheel.read(metadata_paths[0]))
    package = canonicalize_name(str(metadata["Name"]))
    version = str(metadata["Version"])
    parse_version(version)
    lfx_specifiers = _lfx_specifiers(metadata.get_all("Requires-Dist") or ())
    return WheelArtifact(
        path=path,
        package=package,
        version=version,
        filename=path.name,
        sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        content_digest=wheel_content_digest(path),
        lfx_floor=_lfx_floor(lfx_specifiers),
        lfx_range=",".join(lfx_specifiers) or None,
    )


def _lfx_floor(specifiers: Iterable[str]) -> str | None:
    """Return the lower lfx bound a wheel was built for, or None when it declares none."""
    for specifier in specifiers:
        minimum, _ = _minimum_and_upper(specifier)
        if minimum is None:
            continue
        try:
            parse_version(minimum)
        except PlanError:
            continue
        return minimum
    return None


def observe_artifact(artifact: WheelArtifact, client: IndexClient) -> ArtifactObservation:
    """Compare one local artifact with the public package index."""
    _ensure_not_behind_public_latest(artifact.package, artifact.version, artifact.lfx_floor, client)
    release = client.get_release(artifact.package, artifact.version)
    if release is None:
        return ArtifactObservation(
            package=artifact.package,
            version=artifact.version,
            filename=artifact.filename,
            sha256=artifact.sha256,
            content_digest=artifact.content_digest,
            state="missing",
            action="publish",
            observed_digests=(),
            remediation=f"publish {artifact.package} {artifact.version}, then wait for public-index propagation",
        )

    urls = release.get("urls", [])
    wheel_urls = [item for item in urls if item.get("packagetype") == "bdist_wheel"]
    for item in wheel_urls:
        published_sha = str(item.get("digests", {}).get("sha256", ""))
        if published_sha and published_sha == artifact.sha256:
            return ArtifactObservation(
                package=artifact.package,
                version=artifact.version,
                filename=artifact.filename,
                sha256=artifact.sha256,
                content_digest=artifact.content_digest,
                state="matching",
                action="reuse",
                observed_digests=(published_sha,),
                remediation="none; the matching artifact is already public",
            )

    observed: list[str] = []
    for item in wheel_urls:
        url = str(item.get("url", ""))
        if not url:
            continue
        published_content_digest = wheel_content_digest(client.download(url))
        observed.append(published_content_digest)
        if published_content_digest == artifact.content_digest:
            return ArtifactObservation(
                package=artifact.package,
                version=artifact.version,
                filename=artifact.filename,
                sha256=artifact.sha256,
                content_digest=artifact.content_digest,
                state="matching",
                action="reuse",
                observed_digests=tuple(observed),
                remediation="none; normalized wheel content matches the public artifact",
            )

    return ArtifactObservation(
        package=artifact.package,
        version=artifact.version,
        filename=artifact.filename,
        sha256=artifact.sha256,
        content_digest=artifact.content_digest,
        state="mismatch",
        action="fail",
        observed_digests=tuple(observed),
        remediation=(
            f"bump {artifact.package} above {artifact.version}, update its Langflow dependency floor and uv.lock, "
            "then rebuild; PyPI versions are immutable"
        ),
    )


def _ensure_missing_artifacts_fit_lfx_lines(
    artifacts: Sequence[WheelArtifact], observations: Sequence[ArtifactObservation], client: IndexClient
) -> None:
    """Check every wheel that is about to become public against the other lfx lines' bundle minors."""
    for artifact, observation in zip(artifacts, observations, strict=True):
        if observation.state != "missing":
            continue
        if artifact.lfx_floor is None or artifact.lfx_range is None:
            raise PlanError(
                f"{artifact.package} {artifact.version}: the wheel declares no lfx floor, so its lfx line is unknown"
            )
        _ensure_new_version_fits_lfx_line(
            artifact.package, artifact.version, artifact.lfx_range, artifact.lfx_floor, client
        )


def build_artifact_plan(paths: Sequence[Path], client: IndexClient) -> tuple[ArtifactObservation, ...]:
    """Return deterministic public-index observations for built wheels."""
    artifacts = sorted((read_wheel(path) for path in paths), key=lambda item: (item.package, item.version))
    observations = tuple(observe_artifact(artifact, client) for artifact in artifacts)
    _ensure_missing_artifacts_fit_lfx_lines(artifacts, observations, client)
    return observations


def _mismatch_message(observation: ArtifactObservation) -> str:
    observed = ", ".join(observation.observed_digests) or "no comparable wheel content"
    return (
        f"{observation.package} {observation.version}: public artifact does not match the current source. "
        f"Expected content digest {observation.content_digest}; observed {observed}. "
        f"Remediation: {observation.remediation}."
    )


def wait_for_artifacts(
    artifacts: Sequence[WheelArtifact],
    client: IndexClient,
    *,
    attempts: int,
    delay: float,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[ArtifactObservation, ...]:
    """Poll until every artifact is public and content-matching."""
    if attempts < 1:
        raise PlanError("verify attempts must be at least 1")
    latest: tuple[ArtifactObservation, ...] = ()
    for attempt in range(1, attempts + 1):
        latest = tuple(observe_artifact(artifact, client) for artifact in artifacts)
        mismatches = [item for item in latest if item.state == "mismatch"]
        if mismatches:
            raise PlanError("\n".join(_mismatch_message(item) for item in mismatches))
        missing = [item for item in latest if item.state == "missing"]
        if not missing:
            return latest
        if attempt < attempts:
            labels = ", ".join(f"{item.package} {item.version}" for item in missing)
            print(f"Public index has not exposed {labels}; retrying in {delay:g}s ({attempt}/{attempts}).")
            sleep(delay)
    details = "; ".join(
        f"{item.package} {item.version} missing (expected range/artifact from {item.filename})" for item in latest
    )
    raise PlanError(
        f"Public-index propagation timed out after {attempts} attempts: {details}. "
        "Remediation: confirm the PyPI upload succeeded, then rerun after the version appears."
    )


def _default_publisher(path: Path) -> PublishResult:
    completed = subprocess.run(["uv", "publish", str(path)], check=False, capture_output=True, text=True)
    return PublishResult(completed.returncode, f"{completed.stdout}\n{completed.stderr}".strip())


def publish_artifacts(
    paths: Sequence[Path],
    client: IndexClient,
    *,
    publisher: Callable[[Path], PublishResult] = _default_publisher,
    publish_attempts: int = 5,
    publish_delay: float = 60,
    verify_attempts: int = 10,
    verify_delay: float = 30,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[ArtifactObservation, ...]:
    """Idempotently publish missing wheels, rejecting immutable-version mismatches."""
    artifacts = sorted((read_wheel(path) for path in paths), key=lambda item: (item.package, item.version))
    initial = tuple(observe_artifact(artifact, client) for artifact in artifacts)
    mismatches = [item for item in initial if item.state == "mismatch"]
    if mismatches:
        raise PlanError("\n".join(_mismatch_message(item) for item in mismatches))
    _ensure_missing_artifacts_fit_lfx_lines(artifacts, initial, client)
    missing_names = {(item.package, item.version) for item in initial if item.state == "missing"}
    missing = [artifact for artifact in artifacts if (artifact.package, artifact.version) in missing_names]

    for index, artifact in enumerate(missing):
        for attempt in range(1, publish_attempts + 1):
            print(f"Publishing {artifact.package} {artifact.version} from {artifact.path}")
            result = publisher(artifact.path)
            if result.output:
                print(result.output)
            if result.returncode == 0:
                break
            lowered = result.output.lower()
            if any(marker in lowered for marker in ("already exists", "file already exists", "duplicate")):
                break
            rate_limited = any(
                marker in lowered for marker in ("http 429", "429 too many requests", "too many new projects created")
            )
            if rate_limited and attempt < publish_attempts:
                print(
                    f"PyPI rate limited {artifact.package} {artifact.version}; retrying in {publish_delay:g}s "
                    f"({attempt}/{publish_attempts})."
                )
                sleep(publish_delay)
                continue
            raise PlanError(
                f"{artifact.package} {artifact.version}: publish failed after attempt {attempt}/{publish_attempts}. "
                f"Remediation: inspect the uv publish output, correct credentials/rate limits, and rerun. Output: "
                f"{result.output.strip()}"
            )
        if index < len(missing) - 1:
            sleep(publish_delay)
    return wait_for_artifacts(artifacts, client, attempts=verify_attempts, delay=verify_delay, sleep=sleep)


def _plan_payload(plan: Sequence[BundleChange]) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "status": "invalid" if any(entry.errors for entry in plan) else "ready",
        "bundles": [asdict(entry) for entry in plan],
    }


def _artifact_payload(plan: Sequence[ArtifactObservation]) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "status": "invalid" if any(entry.state == "mismatch" for entry in plan) else "ready",
        "artifacts": [asdict(entry) for entry in plan],
    }


def _version_payload(plan: Sequence[VersionTarget]) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "status": "ready",
        "bundles": [asdict(entry) for entry in plan],
    }


def _write_json(payload: dict[str, Any], output: Path | None) -> None:
    rendered = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    if output:
        output.write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")


def _print_change_summary(plan: Sequence[BundleChange]) -> None:
    if not plan:
        print("Bundle release plan: no releasable bundle changes.")
        return
    print("Bundle release plan:")
    for entry in plan:
        previous = entry.base_version or "new"
        status = "invalid" if entry.errors else "ready"
        print(f"- {entry.name}: {previous} -> {entry.version} ({status})")
        for error in entry.errors:
            print(f"  ERROR: {error}")


def _parse_explicit_versions(values: Sequence[str]) -> dict[str, str]:
    result: dict[str, str] = {}
    for value in values:
        if "=" not in value:
            raise PlanError(f"Invalid --version {value!r}; expected package=version")
        package, version = value.split("=", 1)
        parse_version(version)
        result[canonicalize_name(package)] = version
    return result


def _glob_wheels(values: Sequence[str]) -> list[Path]:
    paths = [Path(value) for value in values]
    missing = [str(path) for path in paths if not path.is_file()]
    if missing:
        raise PlanError(f"Wheel files not found: {', '.join(missing)}")
    if not paths:
        raise PlanError("No wheel artifacts supplied")
    return paths


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    plan = subparsers.add_parser("plan", help="generate and validate the changed-bundle release plan")
    plan.add_argument("--base-ref", required=True)
    plan.add_argument("--head-ref")
    plan.add_argument("--output", type=Path)
    plan.add_argument("--check", action="store_true")

    update = subparsers.add_parser("update", help="atomically bump changed bundles and all dependent metadata")
    update.add_argument("--base-ref", required=True)
    update.add_argument("--bump", choices=("patch", "minor", "major"), default="patch")
    update.add_argument("--prerelease")
    update.add_argument("--version", action="append", default=[], metavar="PACKAGE=VERSION")
    update.add_argument("--output", type=Path)

    restamp = subparsers.add_parser(
        "restamp", help="apply one content-aware prerelease version plan to unpublished stable bundles"
    )
    restamp.add_argument("--rc-number", required=True, type=int)
    restamp.add_argument("--lfx-version", required=True)
    restamp.add_argument("--output", type=Path)

    subparsers.add_parser("prepare-lfx-extras", help="adjust bundle requirements for a preview LFX wheel")

    artifacts = subparsers.add_parser("artifacts", help="dry-run a content-aware public-index artifact plan")
    artifacts.add_argument("wheels", nargs="+")
    artifacts.add_argument("--output", type=Path)

    publish = subparsers.add_parser("publish", help="publish missing artifacts and verify public propagation")
    publish.add_argument("wheels", nargs="+")
    publish.add_argument("--publish-attempts", type=int, default=5)
    publish.add_argument("--publish-delay", type=float, default=60)
    publish.add_argument("--verify-attempts", type=int, default=10)
    publish.add_argument("--verify-delay", type=float, default=30)
    publish.add_argument("--output", type=Path)

    verify = subparsers.add_parser("verify", help="wait for exact built artifacts on the public index")
    verify.add_argument("wheels", nargs="+")
    verify.add_argument("--attempts", type=int, default=10)
    verify.add_argument("--delay", type=float, default=30)
    verify.add_argument("--output", type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "plan":
            plan = check_plan_against_index(build_change_plan(args.base_ref, args.head_ref), PyPIClient())
            _print_change_summary(plan)
            _write_json(_plan_payload(plan), args.output)
            if args.check and any(entry.errors for entry in plan):
                return 1
            return 0
        if args.command == "update":
            plan = update_changed_bundles(
                args.base_ref,
                bump=args.bump,
                prerelease=args.prerelease,
                explicit_versions=_parse_explicit_versions(args.version),
            )
            _print_change_summary(plan)
            _write_json(_plan_payload(plan), args.output)
            return 0

        if args.command == "restamp":
            version_plan = restamp_unpublished_bundles(
                args.rc_number,
                args.lfx_version,
                PyPIClient(),
            )
            _write_json(_version_payload(version_plan), args.output)
            return 0

        if args.command == "prepare-lfx-extras":
            prepare_lfx_bundle_extras()
            return 0

        paths = _glob_wheels(args.wheels)
        client = PyPIClient()
        if args.command == "artifacts":
            plan = build_artifact_plan(paths, client)
        elif args.command == "publish":
            plan = publish_artifacts(
                paths,
                client,
                publish_attempts=args.publish_attempts,
                publish_delay=args.publish_delay,
                verify_attempts=args.verify_attempts,
                verify_delay=args.verify_delay,
            )
        elif args.command == "verify":
            artifacts = [read_wheel(path) for path in paths]
            plan = wait_for_artifacts(artifacts, client, attempts=args.attempts, delay=args.delay)
        else:  # pragma: no cover - argparse enforces the command set
            raise PlanError(f"Unsupported command {args.command}")
        _write_json(_artifact_payload(plan), args.output)
        mismatches = [entry for entry in plan if entry.state == "mismatch"]
        if mismatches:
            for observation in mismatches:
                print(_mismatch_message(observation), file=sys.stderr)
            return 1
        return 0
    except PlanError as exc:
        print(f"Bundle release plan failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
