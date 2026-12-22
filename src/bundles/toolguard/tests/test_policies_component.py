import json
import subprocess
import sys
from importlib.metadata import version
from pathlib import Path
from types import SimpleNamespace

import pytest
from lfx.components.models_and_agents import PoliciesComponent as PackagePoliciesComponent
from lfx.components.models_and_agents.policies_component import PoliciesComponent as CompatibilityPoliciesComponent
from lfx_toolguard.components.models_and_agents.policies_component import PoliciesComponent


def test_compatibility_import_preserves_class_identity():
    assert CompatibilityPoliciesComponent is PoliciesComponent
    assert PackagePoliciesComponent is PoliciesComponent
    assert PoliciesComponent.__name__ == "PoliciesComponent"


def test_toolguard_manifest_contract():
    manifest_path = Path(__file__).parents[1] / "src" / "lfx_toolguard" / "extension.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    assert manifest["version"] == version("lfx-toolguard")
    assert manifest["bundles"] == [
        {"name": "toolguard", "path": "components/models_and_agents"},
    ]


def test_code_execution_denied_when_allow_custom_components_setting_is_missing(monkeypatch):
    settings_service = SimpleNamespace(settings=SimpleNamespace())
    monkeypatch.setattr("lfx.services.deps.get_settings_service", lambda: settings_service)

    assert PoliciesComponent._code_execution_allowed() is False


def test_missing_toolguard_error_names_the_supported_pythons(monkeypatch):
    """The bundle omits toolguard on Python 3.15, where the component still loads but cannot run."""
    monkeypatch.setitem(sys.modules, "toolguard", None)
    monkeypatch.setitem(sys.modules, "toolguard.runtime", None)
    monkeypatch.setitem(sys.modules, "toolguard.runtime.runtime", None)

    with pytest.raises(ImportError, match=r"'toolguard' package is required.*use Python 3\.11-3\.14"):
        PoliciesComponent._import_toolguard()


def test_every_module_imports_without_toolguard():
    """Extension discovery imports every module and reports a load error for each one that fails."""
    script = """
import importlib, pkgutil, sys

class HideToolguard:
    def find_spec(self, name, path=None, target=None):
        if name == "toolguard":
            raise ModuleNotFoundError("No module named 'toolguard'", name="toolguard")

sys.meta_path.insert(0, HideToolguard())
import lfx_toolguard
for module in pkgutil.walk_packages(lfx_toolguard.__path__, "lfx_toolguard."):
    importlib.import_module(module.name)
    print(module.name)
"""
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=False)  # noqa: S603

    assert result.returncode == 0, result.stderr
    assert "lfx_toolguard.components.models_and_agents.policies.llm_wrapper" in result.stdout.splitlines()
