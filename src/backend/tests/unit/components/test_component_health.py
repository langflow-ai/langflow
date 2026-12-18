"""Component health: every component that imports must load and pass static sanity checks.

One case per component, discovered the way the runtime loader does: the in-tree
``lfx.components`` walk (``deactivated/`` and shim packages excluded) plus every installed
extension bundle. Each case (a) instantiates the component and builds its frontend node
like the loader, (b) checks dropdown labels the code compares against, and (c) checks
kwargs passed to imported third-party callables. A second test loads each component from
its source like a flow and checks the pydantic models that source defines are complete.
Components whose optional dependencies are missing are skipped with the reason.
"""

from __future__ import annotations

import contextlib
import importlib
import inspect
import pkgutil
from pathlib import Path
from typing import TYPE_CHECKING
from unittest import mock

import lfx.components as components_pkg
import pytest
from lfx.custom.eval import eval_custom_component_code
from lfx.custom.utils import create_component_template
from lfx.extension.loader import _orchestrator as loader_orchestrator
from lfx.extension.loader import load_inline_bundle, load_installed_extensions, load_lfx_bundles_extensions
from lfx.interface.components import (
    _claimed_official_bundles,
    _discover_component_skip_dirs,
    _warm_circular_imports,
)

from tests.unit.components.component_health_rules import (
    find_incomplete_models,
    find_label_mismatches,
    find_missing_imports,
    find_rejected_component_kwargs,
    is_missing_dependency,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from lfx.extension.loader import LoadResult

_CATEGORY_INDEX = 2
# Empty this once langflow-ai/langflow#16928 merges: strict xfail turns each fixed case into a failure.
_UNFINISHED_MODEL_COMPONENTS = frozenset(
    {
        "lfx.components.tools.google_serper_api.GoogleSerperAPIComponent",
        "lfx.components.tools.search_api.SearchAPIComponent",
        "lfx.components.tools.serp_api.SerpAPIComponent",
        "lfx.components.tools.yahoo_finance.YfinanceToolComponent",
        "ext:glean:GleanSearchAPIComponent@official",
        "ext:notion:NotionPageUpdate@official",
        "ext:serpapi:SerpComponent@official",
        "ext:yahoosearch:YfinanceComponent@official",
    }
)
_UNFINISHED_MODEL_XFAIL = pytest.mark.xfail(
    strict=True, reason="unfinished pydantic models in component code; fixed by langflow-ai/langflow#16928"
)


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


@contextlib.contextmanager
def _capture_import_causes() -> Iterator[dict[str, BaseException]]:
    """Keep the exception behind each bundle import failure; the loader's errors carry only its text."""
    causes: dict[str, BaseException] = {}
    import_bundle_module = loader_orchestrator.import_bundle_module

    def capture(module_name: str, file_path: Path):
        module, error, cause = import_bundle_module(module_name, file_path)
        if cause is not None:
            causes[str(file_path)] = cause
        return module, error, cause

    with mock.patch.object(loader_orchestrator, "import_bundle_module", capture):
        yield causes


def _bundle_result_cases(result: LoadResult, causes: dict[str, BaseException]) -> list:
    cases = [pytest.param(loaded.klass, loaded.module_name, id=loaded.namespaced_id) for loaded in result.components]
    for error in result.errors:
        case_id = f"ext:{result.bundle}:{error.code}"
        # Same classification as the in-tree walk: only an ImportError for an absent package skips.
        cause = causes.get(error.location or "")
        is_missing = isinstance(cause, ImportError) and is_missing_dependency(cause)
        marks = [pytest.mark.skip(reason=f"missing optional dependency: {error.message}")] if is_missing else []
        cases.append(pytest.param(RuntimeError(str(error)), case_id, id=case_id, marks=marks))
    return cases


def _bundle_cases() -> tuple[list, int]:
    with _capture_import_causes() as causes:
        installed = load_installed_extensions()
        metapackage = load_lfx_bundles_extensions(claimed_bundles=_claimed_official_bundles(installed, []))
    cases = [case for result in [*installed, *metapackage] for case in _bundle_result_cases(result, causes)]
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


_CODE_CASES = [
    pytest.param(
        *case.values,
        id=case.id,
        marks=[*case.marks, *([_UNFINISHED_MODEL_XFAIL] if case.id in _UNFINISHED_MODEL_COMPONENTS else [])],
    )
    for case in _CASES
]


@pytest.mark.parametrize(("component", "module_name"), _CODE_CASES)
def test_component_should_define_complete_models_when_loaded_from_code(component, module_name):
    if isinstance(component, Exception):
        pytest.skip(f"{module_name} failed to import; the static-checks case reports it")
    source = Path(inspect.getsourcefile(component)).read_text(encoding="utf-8")
    try:
        loaded = eval_custom_component_code(source, component.__name__)
    except ValueError as exc:
        cause = exc.__cause__
        if isinstance(cause, ImportError) and is_missing_dependency(cause):
            pytest.skip(f"missing optional dependency: {cause}")
        raise

    problems = find_incomplete_models(loaded)

    assert not problems, f"{module_name}:\n" + "\n".join(problems)


def test_discovery_should_find_in_tree_and_bundle_components():
    assert sum(1 for case in _CASES if isinstance(case.values[0], type)) > 0
    assert any(isinstance(case.values[0], type) for case in _BUNDLE_CASES)


def test_discovery_should_include_metapackage_components_when_lfx_bundles_is_installed():
    # This importorskip also enrolls the file in CI's bundles-installed job (python_test.yml).
    pytest.importorskip("lfx_bundles")
    assert _METAPACKAGE_COMPONENT_COUNT > 0


def test_bundle_import_failures_should_skip_absent_packages_but_fail_removed_submodules(tmp_path):
    bundle_root = tmp_path / "health_probe"
    bundle_root.mkdir()
    (bundle_root / "absent.py").write_text("import surely_not_an_installed_package_xyz\n")
    (bundle_root / "removed.py").write_text("import json.gone\n")
    (bundle_root / "renamed.py").write_text("from json import NoSuchName\n")
    (bundle_root / "crashes.py").write_text("raise ValueError('boom')\n")

    with _capture_import_causes() as causes:
        result = load_inline_bundle(bundle_root, module_namespace="_lfx_health_probe")
    skipped = {
        Path(error.location).name: bool(case.marks)
        for error, case in zip(result.errors, _bundle_result_cases(result, causes), strict=True)
    }

    assert skipped == {"absent.py": True, "removed.py": False, "renamed.py": False, "crashes.py": False}
