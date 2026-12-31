"""Contract tests for the runnable, bundle-free ``langflow-base`` distribution."""

from __future__ import annotations

from pathlib import Path

import pytest
from packaging.markers import Marker
from packaging.requirements import Requirement

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 compatibility
    import tomli as tomllib

REPO_ROOT = Path(__file__).resolve().parents[4]
BASE_ROOT = REPO_ROOT / "src" / "backend" / "base"


def _load_pyproject(path: Path) -> dict:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def _core_requirements(project: dict, dependency: str) -> list[Requirement]:
    values = project["dependencies"] + [
        value for requirements in project["optional-dependencies"].values() for value in requirements
    ]
    return [requirement for value in values if (requirement := Requirement(value)).name == dependency]


def test_langflow_base_metadata_contract():
    project = _load_pyproject(BASE_ROOT / "pyproject.toml")["project"]
    root_project = _load_pyproject(REPO_ROOT / "pyproject.toml")["project"]

    assert project["name"] == "langflow-base"
    assert project["version"] == root_project["version"]
    assert project["requires-python"] == root_project["requires-python"]
    assert project["optional-dependencies"]["complete"] == []
    assert project["optional-dependencies"]["all"] == []
    assert project["scripts"] == {"langflow": "langflow.langflow_launcher:main"}


def test_langflow_base_default_is_service_complete_without_extensions_or_torch():
    """Keep the base distribution complete while publishing its LiteLLM guard."""
    project = _load_pyproject(BASE_ROOT / "pyproject.toml")["project"]
    requirements = [Requirement(requirement) for requirement in project["dependencies"]]
    requirement_names = {requirement.name for requirement in requirements}

    assert {
        "redis",
        "mcp",
        "kubernetes",
        "aiobotocore",
        "langfuse",
        "langwatch",
        "langsmith",
        "arize-phoenix-otel",
        "openinference-instrumentation-langchain",
        "opik",
        "traceloop-sdk",
        "openlayer",
    } <= requirement_names
    assert not any(name.startswith("lfx-") for name in requirement_names)
    assert requirement_names.isdisjoint({"torch", "torchvision", "chromadb", "langchain-chroma", "altk"})

    # Opik brings in LiteLLM, so the default metadata must publish its security guard per Python line.
    litellm_requirements = [requirement for requirement in requirements if requirement.name == "litellm"]
    stable_env = {"python_version": "3.14", "python_full_version": "3.14.0", "sys_platform": "linux"}
    preview_env = {"python_version": "3.15", "python_full_version": "3.15.0", "sys_platform": "linux"}

    stable_active = [req for req in litellm_requirements if req.marker is None or req.marker.evaluate(stable_env)]
    assert len(stable_active) == 1
    assert "1.107.0" not in stable_active[0].specifier
    assert "1.109.0" not in stable_active[0].specifier
    assert "1.109.1" in stable_active[0].specifier
    assert "1.109.5" in stable_active[0].specifier
    assert "1.110.0" not in stable_active[0].specifier

    preview_active = [req for req in litellm_requirements if req.marker is None or req.marker.evaluate(preview_env)]
    assert len(preview_active) == 1
    assert str(preview_active[0].specifier) == "==1.110.4"

    lock = _load_pyproject(REPO_ROOT / "uv.lock")
    litellm_locked = [pkg for pkg in lock["package"] if pkg["name"] == "litellm"]
    for env, expected_version in ((stable_env, "1.109.5"), (preview_env, "1.110.4")):
        resolved = [
            pkg["version"]
            for pkg in litellm_locked
            if not pkg.get("resolution-markers")
            or any(Marker(marker).evaluate(env) for marker in pkg["resolution-markers"])
        ]
        assert resolved == [expected_version]


@pytest.mark.parametrize(
    ("distribution", "dependency"),
    [
        ("src/backend/base", "dynaconf"),
        ("src/backend/base", "ibm-watsonx-ai"),
        ("src/backend/base", "langchain-ibm"),
        ("src/backend/base", "openinference-instrumentation-langchain"),
        ("src/bundles/ibm", "ibm-watsonx-ai"),
        ("src/bundles/ibm", "ibm-watsonx-orchestrate-clients"),
        ("src/bundles/ibm", "ibm-watsonx-orchestrate-core"),
        ("src/bundles/ibm", "langchain-ibm"),
        ("src/bundles/toolguard", "toolguard"),
    ],
)
def test_default_install_omits_dependencies_that_reject_python_315(distribution, dependency):
    """These releases declare Requires-Python <3.15, so pip cannot install Langflow on 3.15 while it needs them."""
    project = _load_pyproject(REPO_ROOT / distribution / "pyproject.toml")["project"]
    requirements = [
        requirement for value in project["dependencies"] if (requirement := Requirement(value)).name == dependency
    ]

    def active(python_version: str) -> list[Requirement]:
        env = {"python_version": python_version, "python_full_version": f"{python_version}.0", "sys_platform": "linux"}
        return [req for req in requirements if req.marker is None or req.marker.evaluate(env)]

    assert len(active("3.11")) == 1
    assert len(active("3.14")) == 1
    assert active("3.15") == []


def test_langflow_base_rejects_weaviate_clients_that_predate_httpx():
    """Python 3.15 resolves httpx 0.29, which only the pre-httpx 4.4 betas of weaviate-client accept."""
    project = _load_pyproject(BASE_ROOT / "pyproject.toml")["project"]
    dependencies = [Requirement(value) for value in project["dependencies"]]
    requirements = [requirement for requirement in dependencies if requirement.name == "weaviate-client"]

    assert len(requirements) == 1
    assert requirements[0].marker is None
    assert not requirements[0].specifier.contains("4.4b6", prereleases=True)


def test_full_langflow_consumes_base_workspace_distribution():
    root = _load_pyproject(REPO_ROOT / "pyproject.toml")
    root_project = root["project"]
    root_requirements = [Requirement(requirement) for requirement in root_project["dependencies"]]

    assert "src/backend/base" in root["tool"]["uv"]["workspace"]["members"]
    assert "src/langflow-core" not in root["tool"]["uv"]["workspace"]["members"]
    assert root["tool"]["uv"]["sources"]["langflow-base"] == {"workspace": True}
    assert "langflow-core" not in root["tool"]["uv"]["sources"]
    version = root_project["version"]
    assert f"langflow-base=={version}" in root_project["dependencies"]
    assert root_project["optional-dependencies"]["audio"] == [f"langflow-base[audio]=={version}"]
    assert root_project["optional-dependencies"]["postgresql"] == [f"langflow-base[postgresql]=={version}"]
    assert all(
        str(requirement.specifier) == f"=={version}"
        for requirement in _core_requirements(root_project, "langflow-base")
    )
    assert "langflow-base" in {requirement.name for requirement in root_requirements}
    assert any(requirement.name.startswith("lfx-") for requirement in root_requirements)


def test_langflow_base_pins_the_workspace_lfx_distribution():
    project = _load_pyproject(BASE_ROOT / "pyproject.toml")["project"]
    lfx_project = _load_pyproject(REPO_ROOT / "src/lfx/pyproject.toml")["project"]
    requirements = _core_requirements(project, "lfx")

    assert any(requirement.marker is None for requirement in requirements)
    assert all(str(requirement.specifier) == f"=={lfx_project['version']}" for requirement in requirements)


def test_langflow_base_is_the_only_langflow_console_script_owner():
    root = _load_pyproject(REPO_ROOT / "pyproject.toml")
    workspace_members = root["tool"]["uv"]["workspace"]["members"]
    distribution_pyprojects = sorted({REPO_ROOT / member / "pyproject.toml" for member in workspace_members})
    langflow_script_owners = [
        pyproject
        for pyproject in distribution_pyprojects
        if "langflow" in _load_pyproject(pyproject)["project"].get("scripts", {})
    ]

    assert langflow_script_owners == [BASE_ROOT / "pyproject.toml"]


def test_langflow_core_distribution_is_retired():
    assert not (REPO_ROOT / "src" / "langflow-core" / "pyproject.toml").exists()


def test_makefile_exposes_only_base_and_full_distribution_targets():
    makefile = (REPO_ROOT / "Makefile").read_text(encoding="utf-8")

    assert "build_langflow_base:" in makefile
    assert "publish_base:" in makefile
    assert "build_langflow_core:" not in makefile
    assert "publish_core:" not in makefile


def test_makefile_patch_keeps_full_base_and_lfx_versions_aligned():
    makefile = (REPO_ROOT / "Makefile").read_text(encoding="utf-8")

    assert "Updating langflow-base pyproject.toml" in makefile
    assert "fname='src/backend/base/pyproject.toml'" in makefile
    assert "langflow-base==$$LANGFLOW_VERSION" in makefile
    assert "langflow-base[audio]==$$LANGFLOW_VERSION" in makefile
    assert "langflow-base[postgresql]==$$LANGFLOW_VERSION" in makefile
    assert "LFX (synced): $$LANGFLOW_VERSION" in makefile
    assert "langflow-core" not in makefile
