"""Block compromised LiteLLM releases through normal package requirements."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
import tomllib
from packaging.markers import Marker
from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(
    params=[
        ("src/backend/base/pyproject.toml", None, "3.14", "linux", "1.109.5"),
        ("src/backend/base/pyproject.toml", None, "3.15", "linux", "1.110.4"),
        ("src/backend/base/pyproject.toml", "litellm", "3.14", "linux", "1.109.5"),
        ("src/backend/base/pyproject.toml", "litellm", "3.15", "linux", "1.110.4"),
        ("src/bundles/toolguard/pyproject.toml", None, "3.14", "linux", "1.109.5"),
        ("src/bundles/toolguard/pyproject.toml", None, "3.15", "linux", "1.110.4"),
        ("src/bundles/lfx-bundles/pyproject.toml", "cuga", "3.13", "linux", "1.109.5"),
        ("src/bundles/lfx-bundles/pyproject.toml", "cuga", "3.13", "darwin", "1.109.5"),
    ]
)
def litellm_guard(request: pytest.FixtureRequest) -> tuple[Requirement, str]:
    """Select the published requirement for the target environment before running pip locally."""
    manifest, extra, python_version, platform, expected = request.param
    project = tomllib.loads((ROOT / manifest).read_text())["project"]
    dependencies = project["dependencies"] if extra is None else project["optional-dependencies"][extra]
    guards = [Requirement(value) for value in dependencies if Requirement(value).name == "litellm"]
    assert guards, "Standalone installs need a published requirement, not just a workspace constraint"
    env = {
        "python_version": python_version,
        "python_full_version": f"{python_version}.0",
        "sys_platform": platform,
        "platform_machine": "arm64" if platform == "darwin" else "x86_64",
    }
    active = [guard for guard in guards if guard.marker is None or guard.marker.evaluate(env)]
    assert len(active) == 1, f"Expected one LiteLLM requirement for {request.param}, got {active}"
    guard = active[0]
    assert guard.marker is not None
    assert "1.107.0" not in guard.specifier
    assert "1.109.0" not in guard.specifier
    assert "1.103.0" not in guard.specifier
    if python_version != "3.15":
        assert "1.109.1" in guard.specifier
    else:
        assert str(guard.specifier) == "==1.110.4"
    assert expected in guard.specifier
    # The local pip process may run on a different Python or platform.
    guard.marker = None
    return guard, expected


def test_workspace_excludes_compromised_release_without_overriding_upstream_caps() -> None:
    settings = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["uv"]
    assert not any(Requirement(value).name == "litellm" for value in settings["override-dependencies"])
    guards = [
        Requirement(value) for value in settings["constraint-dependencies"] if Requirement(value).name == "litellm"
    ]
    for guard in guards:
        assert "1.107.0" not in guard.specifier
        assert "1.109.0" not in guard.specifier

    base_project = tomllib.loads((ROOT / "src/backend/base/pyproject.toml").read_text())["project"]
    toolguard_project = tomllib.loads((ROOT / "src/bundles/toolguard/pyproject.toml").read_text())["project"]
    declaration_sets = (
        ("workspace constraint-dependencies", guards),
        (
            "langflow-base dependencies",
            [Requirement(v) for v in base_project["dependencies"] if Requirement(v).name == "litellm"],
        ),
        (
            "langflow-base[litellm]",
            [
                Requirement(v)
                for v in base_project["optional-dependencies"]["litellm"]
                if Requirement(v).name == "litellm"
            ],
        ),
        (
            "lfx-toolguard dependencies",
            [Requirement(v) for v in toolguard_project["dependencies"] if Requirement(v).name == "litellm"],
        ),
    )

    lock = tomllib.loads((ROOT / "uv.lock").read_text())
    litellm_packages = [package for package in lock["package"] if package["name"] == "litellm"]
    assert litellm_packages
    for python_version in ("3.11", "3.12", "3.13", "3.14", "3.15"):
        env = {
            "python_version": python_version,
            "python_full_version": f"{python_version}.0",
            "sys_platform": "linux",
            "platform_machine": "x86_64",
        }
        locked_versions = {
            package["version"]
            for package in litellm_packages
            if not package.get("resolution-markers")
            or any(Marker(marker).evaluate(env) for marker in package["resolution-markers"])
        }
        expected = {"1.110.4"} if python_version == "3.15" else {"1.109.5"}
        assert locked_versions == expected
        for label, declarations in declaration_sets:
            active = [decl for decl in declarations if decl.marker is None or decl.marker.evaluate(env)]
            assert len(active) == 1, f"Expected one {label} requirement on Python {python_version}, got {active}"
            assert all(version in active[0].specifier for version in locked_versions)


@pytest.fixture
def offline_resolver(tmp_path: Path):
    """Resolve harmless metadata-only wheels with pip; never download or execute the malicious artifact."""

    def resolve(guard: Requirement | None, *, pinned_version: str | None = None) -> subprocess.CompletedProcess[str]:
        """Resolve harmless local wheels to exercise the published version guard."""
        dependencies = ["upstream"] + ([str(guard)] if guard else [])
        for name, version, requirements in (
            ("litellm", "1.103.10", []),
            ("litellm", "1.103.11", []),
            ("litellm", "1.109.0", []),
            ("litellm", "1.109.1", []),
            ("litellm", "1.109.5", []),
            ("litellm", "1.110.0", []),
            ("litellm", "1.110.4", []),
            ("litellm", "1.110.5", []),
            ("litellm", "1.107.0", []),
            ("upstream", "1.0.0", ["litellm>=1.103.1"]),
            ("consumer", "1.0.0", dependencies),
        ):
            dist_info = f"{name}-{version}.dist-info"
            metadata = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
            metadata += "".join(f"Requires-Dist: {requirement}\n" for requirement in requirements)
            with zipfile.ZipFile(tmp_path / f"{name}-{version}-py3-none-any.whl", "w") as wheel:
                wheel.writestr(f"{dist_info}/METADATA", metadata)
                wheel.writestr(f"{dist_info}/WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
                wheel.writestr(f"{dist_info}/RECORD", "")
        env = {key: value for key, value in os.environ.items() if not key.startswith(("UV_", "PIP_"))}
        env["PIP_CONFIG_FILE"] = os.devnull
        return subprocess.run(  # noqa: S603
            [
                sys.executable,
                "-m",
                "pip",
                "install",
                "--dry-run",
                "--ignore-installed",
                "--no-index",
                "--no-cache-dir",
                "--disable-pip-version-check",
                "--find-links",
                str(tmp_path),
                "--report",
                str(tmp_path / "resolved.json"),
                "consumer",
                *([f"litellm=={pinned_version}"] if pinned_version else []),
            ],
            cwd=tmp_path,
            env=env,
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )

    return resolve


def test_published_requirement_protects_transitive_install_without_lockfile(
    litellm_guard: tuple[Requirement, str], offline_resolver, tmp_path: Path
) -> None:
    """Resolve the expected LiteLLM release for each published constraint."""
    guard, expected = litellm_guard
    unprotected = offline_resolver(None)
    assert unprotected.returncode == 0, unprotected.stdout + unprotected.stderr
    before = json.loads((tmp_path / "resolved.json").read_text())
    before_versions = {item["metadata"]["name"]: item["metadata"]["version"] for item in before["install"]}
    assert before_versions["litellm"] == "1.110.5"

    protected = offline_resolver(guard)
    assert protected.returncode == 0, protected.stdout + protected.stderr
    after = json.loads((tmp_path / "resolved.json").read_text())
    versions = {item["metadata"]["name"]: item["metadata"]["version"] for item in after["install"]}
    assert versions["litellm"] == expected


@pytest.mark.parametrize("pinned_version", ["1.107.0", "1.109.0"])
def test_published_requirement_rejects_explicit_unsafe_release(
    litellm_guard: tuple[Requirement, str], offline_resolver, pinned_version: str
) -> None:
    guard, _ = litellm_guard
    result = offline_resolver(guard, pinned_version=pinned_version)
    assert result.returncode != 0
    assert "ResolutionImpossible" in result.stderr
