"""Regression: the IBM bundle must import without ibm-db (``ibm_db_dbi``).

``ibm-db`` ships no linux/aarch64 wheel, so ``lfx-ibm`` has to load on that
arch even though the DB2 vector store cannot run there -- the watsonx
components still can, and the extension loader expects component imports to
degrade gracefully rather than break discovery.

These tests *simulate* the driver's absence (a ``None`` entry in
``sys.modules`` makes ``import ibm_db_dbi`` raise ``ImportError`` -- the same
trick the in-tree missing-package test uses), so they run on every platform,
including the x86_64 CI runners where ibm-db is installed. They guard against
re-introducing a module-level ``import ibm_db_dbi`` in ``db2vs.py``.
"""

import importlib
import sys

import pytest

_WATSONX_SDKS = ("langchain_ibm", "ibm_watsonx_ai")


def _bundle_module_names() -> list[str]:
    return [name for name in sys.modules if name == "lfx_ibm" or name.startswith("lfx_ibm.")]


@pytest.fixture
def without_ibm_db():
    """Make the ibm-db driver look uninstalled (as on linux/aarch64).

    The whole ``lfx_ibm`` module tree is snapshotted, dropped, and restored
    wholesale. A partial delete-and-reimport (the previous monkeypatch
    approach) leaves ``sys.modules`` and the parent packages' submodule
    attribute bindings incoherent for the *next* test: entries created
    during the test survive teardown, and a re-imported parent never regains
    the submodule attributes that ``mock.patch`` target resolution walks on
    Python 3.10 (3.11+ mock resolves via ``sys.modules`` and tolerates it).
    """
    saved = {name: sys.modules[name] for name in _bundle_module_names()}
    for name in saved:
        del sys.modules[name]
    sys.modules["ibm_db"] = None
    sys.modules["ibm_db_dbi"] = None
    try:
        yield
    finally:
        for name in ("ibm_db", "ibm_db_dbi"):
            sys.modules.pop(name, None)
        # Drop everything imported under the simulated absence, then put the
        # original, mutually-consistent module tree back.
        for name in _bundle_module_names():
            del sys.modules[name]
        sys.modules.update(saved)


@pytest.mark.usefixtures("without_ibm_db")
def test_db2vs_module_imports_without_ibm_db():
    """db2vs must import with no module-level ibm_db_dbi dependency."""
    module = importlib.import_module("lfx_ibm.components.ibm.db2vs")
    assert module is not None


@pytest.mark.usefixtures("without_ibm_db")
def test_bundle_components_import_without_ibm_db():
    """The bundle package and all its components import without the driver."""
    from lfx_ibm.components.ibm import (
        DB2VectorStoreComponent,
        WatsonxAIComponent,
        WatsonxEmbeddingsComponent,
    )

    assert DB2VectorStoreComponent is not None
    assert WatsonxAIComponent is not None
    assert WatsonxEmbeddingsComponent is not None


@pytest.mark.usefixtures("without_ibm_db")
def test_db2_vector_store_use_raises_clean_import_error():
    """Using the DB2 vector store without the driver raises a clean ImportError."""
    from lfx_ibm.components.ibm import DB2VectorStoreComponent

    with pytest.raises(ImportError, match="ibm_db"):
        DB2VectorStoreComponent().build_vector_store()


@pytest.fixture
def without_watsonx_sdks(monkeypatch):
    """Make the watsonx.ai SDKs look uninstalled, as on Python 3.15 where the bundle omits them."""
    saved = {name: sys.modules.pop(name) for name in _bundle_module_names()}
    for name in [*_WATSONX_SDKS, *(name for name in sys.modules if name.startswith("ibm_watsonx_ai."))]:
        monkeypatch.delitem(sys.modules, name, raising=False)

    class _BlockSdks:
        def find_spec(self, fullname, path=None, target=None):  # noqa: ARG002
            if fullname.split(".")[0] in _WATSONX_SDKS:
                msg = f"No module named {fullname!r}"
                raise ModuleNotFoundError(msg, name=fullname.split(".")[0])

    monkeypatch.setattr(sys, "meta_path", [_BlockSdks(), *sys.meta_path])
    try:
        yield
    finally:
        for name in _bundle_module_names():
            del sys.modules[name]
        sys.modules.update(saved)


@pytest.mark.usefixtures("without_watsonx_sdks")
@pytest.mark.parametrize(
    ("component_name", "endpoint_field", "build_method", "missing"),
    [
        ("WatsonxAIComponent", "base_url", "build_model", "langchain-ibm"),
        ("WatsonxEmbeddingsComponent", "url", "build_embeddings", "ibm-watsonx-ai"),
    ],
)
def test_watsonx_components_explain_missing_sdk(component_name, endpoint_field, build_method, missing):
    """Without the SDKs, the components import and building them names the package and the supported Pythons."""
    from lfx_ibm.components.ibm import watsonx, watsonx_embeddings

    module = watsonx if component_name == "WatsonxAIComponent" else watsonx_embeddings
    component = getattr(module, component_name)(
        **{endpoint_field: "https://us-south.ml.cloud.ibm.com"},
        api_key="tenant-key",  # pragma: allowlist secret
        project_id="project",
        space_id="",
        model_name="ibm/granite-3-8b-instruct",
    )

    with pytest.raises(ModuleNotFoundError, match=rf"{missing}.*use Python 3\.11-3\.14"):
        getattr(component, build_method)()
