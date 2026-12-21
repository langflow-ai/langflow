"""Regression test for #12228.

When langflow-ide logs through litellm (e.g. to langfuse), litellm imports
its proxy server module, which in turn needs `apscheduler` and `cryptography`
at runtime. These are normally shipped via the much larger `litellm[proxy]`
extra. We add the specific modules directly to the `litellm` optional
dependency group, and this test guards against them being dropped.
"""

from __future__ import annotations

import sys
from pathlib import Path

from packaging.markers import Marker
from packaging.requirements import Requirement
from packaging.version import Version

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

REQUIRED_PACKAGES = ("apscheduler", "cryptography")
REPO_ROOT = Path(__file__).resolve().parents[4]


def _load_base_pyproject() -> dict:
    pyproject_path = Path(__file__).resolve().parents[2] / "base" / "pyproject.toml"
    assert pyproject_path.is_file(), f"pyproject.toml not found at {pyproject_path}"
    with pyproject_path.open("rb") as f:
        return tomllib.load(f)


def _load_workspace_pyproject() -> dict:
    with (REPO_ROOT / "pyproject.toml").open("rb") as f:
        return tomllib.load(f)


def _active_litellm_constraint(python_version: str) -> Requirement:
    constraints = _load_workspace_pyproject()["tool"]["uv"]["constraint-dependencies"]
    requirements = [Requirement(spec) for spec in constraints if Requirement(spec).name == "litellm"]
    active = [
        requirement
        for requirement in requirements
        if requirement.marker is None
        or requirement.marker.evaluate(
            environment={"python_version": python_version, "python_full_version": f"{python_version}.0"}
        )
    ]
    assert len(active) == 1
    return active[0]


def _package_name(spec: str) -> str:
    # Strip extras, version specifiers, and markers.
    for sep in ("[", " ", ";", "=", "<", ">", "!", "~"):
        if sep in spec:
            spec = spec.split(sep, 1)[0]
    return spec.strip().lower()


def test_litellm_optional_dependency_includes_runtime_proxy_modules() -> None:
    pyproject = _load_base_pyproject()
    optional = pyproject["project"]["optional-dependencies"]
    assert "litellm" in optional, "Expected `litellm` optional-dependency group in base/pyproject.toml"

    litellm_specs = optional["litellm"]
    names = {_package_name(s) for s in litellm_specs}

    missing = [pkg for pkg in REQUIRED_PACKAGES if pkg not in names]
    assert not missing, (
        f"The `litellm` optional-dependency group is missing required runtime packages: {missing}. "
        f"These are needed when langflow-ide invokes litellm's proxy server module for logging "
        f"(see issue #12228). Current specs: {litellm_specs}"
    )


def _active_litellm_requirement(specs: list[str], python_version: str) -> Requirement:
    requirements = [Requirement(spec) for spec in specs if Requirement(spec).name == "litellm"]
    active = [
        requirement
        for requirement in requirements
        if requirement.marker is None
        or requirement.marker.evaluate(
            environment={"python_version": python_version, "python_full_version": f"{python_version}.0"}
        )
    ]
    assert len(active) == 1
    return active[0]


def test_litellm_dependent_extras_are_available_on_python_314() -> None:
    """LiteLLM and the extras that require it must resolve cleanly on Python 3.14 and preview 3.15."""
    optional = _load_base_pyproject()["project"]["optional-dependencies"]

    stable_litellm = _active_litellm_requirement(optional["litellm"], "3.14")
    assert any(spec.operator == ">=" and spec.version == "1.109.1" for spec in stable_litellm.specifier)
    assert "1.109.5" in stable_litellm.specifier
    assert "1.110.0" not in stable_litellm.specifier

    preview_litellm = _active_litellm_requirement(optional["litellm"], "3.15")
    assert str(preview_litellm.specifier) == "==1.110.4"

    with (REPO_ROOT / "uv.lock").open("rb") as lock_file:
        litellm_locked = [pkg for pkg in tomllib.load(lock_file)["package"] if pkg["name"] == "litellm"]
    for python_version, expected in (("3.14", "1.109.5"), ("3.15", "1.110.4")):
        env = {"python_version": python_version, "python_full_version": f"{python_version}.0", "sys_platform": "linux"}
        resolved = [
            pkg["version"]
            for pkg in litellm_locked
            if not pkg.get("resolution-markers")
            or any(Marker(marker).evaluate(env) for marker in pkg["resolution-markers"])
        ]
        assert resolved == [expected]

    opik = next(Requirement(spec) for spec in optional["opik"] if Requirement(spec).name == "opik")
    assert opik.marker is None

    toolguard = next(Requirement(spec) for spec in optional["toolguard"] if Requirement(spec).name == "lfx")
    assert "toolguard" in toolguard.extras
    assert toolguard.marker is None


def test_litellm_constraint_requires_patched_versions_on_all_supported_pythons() -> None:
    """Require the compatible patched security line on every supported Python."""
    vulnerable_versions = (
        "1.96.2",
        "1.101.2",
        "1.102.1",
        "1.103.0",
        "1.103.1",
        "1.103.9",
        "1.103.10",
        "1.104.0rc1",
        "1.107.0",
        "1.109.0",
    )
    for python_version in ("3.10", "3.11", "3.12", "3.13", "3.14", "3.15"):
        specifier = _active_litellm_constraint(python_version).specifier
        if python_version == "3.15":
            assert str(specifier) == "==1.110.4"
        else:
            assert Version("1.109.1") in specifier
            assert Version("1.109.5") in specifier
        assert not specifier.contains("1.110.0", prereleases=True)
        assert Version("2.0.0") not in specifier
        for version in vulnerable_versions:
            assert not specifier.contains(version, prereleases=True)
