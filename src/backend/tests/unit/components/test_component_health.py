"""Component health: every component that imports must load and pass static sanity checks.

One case per component, discovered the way the runtime loader does: the in-tree
``lfx.components`` walk (``deactivated/`` and shim packages excluded) plus every installed
extension bundle. Each case (a) instantiates the component and builds its frontend node
like the loader, (b) checks dropdown labels the code compares against, and (c) checks
kwargs passed to imported third-party callables. Components whose optional dependencies
are missing are skipped with the reason.
"""

from __future__ import annotations

import importlib
import pkgutil

import lfx.components as components_pkg
import pytest
from lfx.custom.utils import create_component_template
from lfx.extension.loader import load_installed_extensions, load_lfx_bundles_extensions
from lfx.interface.components import (
    _claimed_official_bundles,
    _discover_component_skip_dirs,
    _warm_circular_imports,
)

from tests.unit.components.component_health_rules import (
    find_label_mismatches,
    find_missing_imports,
    find_rejected_component_kwargs,
    is_missing_dependency,
)

_IMPORT_FAILED = "module-import-failed"
_MISSING_MODULE_PREFIX = "ModuleNotFoundError:"
_CATEGORY_INDEX = 2


def _in_tree_cases() -> list:
    skip_dirs = _discover_component_skip_dirs(list(components_pkg.__path__))
    _warm_circular_imports()
    cases = []
    for _, modname, _ in pkgutil.walk_packages(components_pkg.__path__, prefix=f"{components_pkg.__name__}."):
        parts = modname.split(".")
        if "deactivated" in modname or (len(parts) > _CATEGORY_INDEX and parts[_CATEGORY_INDEX] in skip_dirs):
            continue
        try:
            module = importlib.import_module(modname)
        except ImportError as exc:
            marks = (
                [pytest.mark.skip(reason=f"missing optional dependency: {exc}")] if is_missing_dependency(exc) else []
            )
            cases.append(pytest.param(exc, modname, id=modname, marks=marks))
            continue
        except Exception as exc:  # a module that raises on import is a broken component
            cases.append(pytest.param(exc, modname, id=modname))
            continue
        # Same component filter as lfx.interface.components._process_single_module.
        cases.extend(
            pytest.param(obj, f"{modname}.{name}", id=f"{modname}.{name}")
            for name, obj in vars(module).items()
            if isinstance(obj, type)
            and obj.__module__ == modname
            and (
                getattr(obj, "code_class_base_inheritance", None) is not None
                or getattr(obj, "_code_class_base_inheritance", None) is not None
            )
        )
    return cases


def _bundle_cases() -> tuple[list, int]:
    installed = load_installed_extensions()
    metapackage = load_lfx_bundles_extensions(claimed_bundles=_claimed_official_bundles(installed, []))
    cases = []
    for result in [*installed, *metapackage]:
        cases.extend(
            pytest.param(loaded.klass, loaded.module_name, id=loaded.namespaced_id) for loaded in result.components
        )
        for error in result.errors:
            case_id = f"ext:{result.bundle}:{error.code}"
            # The loader records the cause as "<ExceptionType>: <message>".
            is_missing = error.code == _IMPORT_FAILED and error.message.startswith(_MISSING_MODULE_PREFIX)
            marks = [pytest.mark.skip(reason=f"missing optional dependency: {error.message}")] if is_missing else []
            cases.append(pytest.param(RuntimeError(str(error)), case_id, id=case_id, marks=marks))
    metapackage_count = sum(len(result.components) for result in metapackage)
    return cases, metapackage_count


_BUNDLE_CASES, _METAPACKAGE_COMPONENT_COUNT = _bundle_cases()
_CASES = [*_in_tree_cases(), *_BUNDLE_CASES]


@pytest.mark.parametrize(("component", "module_name"), _CASES)
def test_component_should_load_and_pass_static_checks(component, module_name):
    if isinstance(component, Exception):
        pytest.fail(f"{module_name} failed to load: {component!r}")

    instance = component()
    create_component_template(component_extractor=instance, module_name=module_name)
    # Graph.add_component serializes through this path; an invalid range_spec only fails here.
    instance.to_frontend_node()
    # A flow run sets every input from the saved node; reserved names like "inputs" raise here.
    instance.set_attributes({name: field.value for name, field in instance._inputs.items()})
    problems = [
        *find_label_mismatches(component, instance.inputs),
        *find_rejected_component_kwargs(component),
        *find_missing_imports(component),
    ]

    assert not problems, f"{module_name}:\n" + "\n".join(problems)


def test_discovery_should_find_in_tree_and_bundle_components():
    assert sum(1 for case in _CASES if isinstance(case.values[0], type)) > 0
    assert any(isinstance(case.values[0], type) for case in _BUNDLE_CASES)


def test_discovery_should_include_metapackage_components_when_lfx_bundles_is_installed():
    # This importorskip also enrolls the file in CI's bundles-installed job (python_test.yml).
    pytest.importorskip("lfx_bundles")
    assert _METAPACKAGE_COMPONENT_COUNT > 0
