"""Tests for Cleanlab bundle components with optional cleanlab-tlm SDK."""

from __future__ import annotations

import builtins
import importlib
import importlib.util
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from lfx.extension.loader._detection import collect_component_classes

REPO_ROOT = Path(__file__).resolve().parents[4]
CLEANLAB_MODULES = (
    "lfx.components.cleanlab",
    "lfx_bundles.cleanlab",
    "lfx_bundles.cleanlab.cleanlab_evaluator",
    "lfx_bundles.cleanlab.cleanlab_rag_evaluator",
    "lfx_bundles.cleanlab.cleanlab_remediator",
)


def _reload_cleanlab_without_sdk(monkeypatch: pytest.MonkeyPatch):
    for mod_name in (*CLEANLAB_MODULES, "cleanlab_tlm"):
        monkeypatch.delitem(sys.modules, mod_name, raising=False)
    monkeypatch.setitem(sys.modules, "cleanlab_tlm", None)
    return importlib.import_module("lfx_bundles.cleanlab")


def test_cleanlab_discovery_and_shim_work_without_sdk(monkeypatch: pytest.MonkeyPatch):
    bundle_pkg = _reload_cleanlab_without_sdk(monkeypatch)
    shim_pkg = importlib.import_module("lfx.components.cleanlab")

    assert bundle_pkg.__all__ == [
        "CleanlabEvaluator",
        "CleanlabRAGEvaluator",
        "CleanlabRemediator",
    ]
    evaluator_cls = bundle_pkg.CleanlabEvaluator
    rag_cls = bundle_pkg.CleanlabRAGEvaluator
    remediator_cls = bundle_pkg.CleanlabRemediator

    assert shim_pkg.CleanlabEvaluator is evaluator_cls
    assert shim_pkg.CleanlabRAGEvaluator is rag_cls
    assert shim_pkg.CleanlabRemediator is remediator_cls

    assert collect_component_classes(importlib.import_module("lfx_bundles.cleanlab.cleanlab_evaluator")) == [
        evaluator_cls
    ]
    assert collect_component_classes(importlib.import_module("lfx_bundles.cleanlab.cleanlab_rag_evaluator")) == [
        rag_cls
    ]
    assert collect_component_classes(importlib.import_module("lfx_bundles.cleanlab.cleanlab_remediator")) == [
        remediator_cls
    ]


def test_cleanlab_remediator_and_passthrough_run_without_sdk(monkeypatch: pytest.MonkeyPatch):
    bundle_pkg = _reload_cleanlab_without_sdk(monkeypatch)

    remediator = bundle_pkg.CleanlabRemediator().set(
        response="Draft answer",
        score=0.4,
        explanation="Low confidence",
        threshold=0.7,
        show_untrustworthy_response=False,
        fallback_text="Fallback answer",
    )
    assert remediator.remediate_response().text == "Fallback answer"

    evaluator = bundle_pkg.CleanlabEvaluator().set(
        prompt="Question",
        response="Answer",
        api_key="test-key",  # pragma: allowlist secret
    )
    assert evaluator.pass_response().text == "Answer"

    rag_evaluator = bundle_pkg.CleanlabRAGEvaluator().set(
        api_key="test-key",  # pragma: allowlist secret
        context="Context",
        query="Question",
        response="Answer",
    )
    assert rag_evaluator.pass_response().text == "Answer"


@pytest.mark.parametrize("method_name", ["get_score", "get_explanation"])
def test_cleanlab_evaluator_reports_actionable_error_when_sdk_missing(
    monkeypatch: pytest.MonkeyPatch,
    method_name: str,
):
    bundle_pkg = _reload_cleanlab_without_sdk(monkeypatch)
    evaluator = bundle_pkg.CleanlabEvaluator().set(
        prompt="What is 2+2?",
        response="4",
        api_key="test-key",  # pragma: allowlist secret
    )

    with pytest.raises(ModuleNotFoundError) as exc_info:
        getattr(evaluator, method_name)()

    message = str(exc_info.value)
    assert exc_info.value.name == "cleanlab_tlm"
    assert "3.11" in message
    assert "3.14" in message
    assert "cleanlab]" in message
    assert "pip install cleanlab-tlm" not in message


@pytest.mark.parametrize(
    "method_name",
    ["get_trust_score", "get_trust_explanation", "get_other_scores", "get_evaluation_summary"],
)
def test_cleanlab_rag_evaluator_reports_actionable_error_when_sdk_missing(
    monkeypatch: pytest.MonkeyPatch,
    method_name: str,
):
    bundle_pkg = _reload_cleanlab_without_sdk(monkeypatch)
    rag_evaluator = bundle_pkg.CleanlabRAGEvaluator().set(
        api_key="test-key",  # pragma: allowlist secret
        context="2+2 equals 4.",
        query="What is 2+2?",
        response="4",
    )

    with pytest.raises(ModuleNotFoundError) as exc_info:
        getattr(rag_evaluator, method_name)()

    message = str(exc_info.value)
    assert exc_info.value.name == "cleanlab_tlm"
    assert "3.11" in message
    assert "3.14" in message
    assert "cleanlab]" in message
    assert "pip install cleanlab-tlm" not in message


@pytest.mark.parametrize(
    "error",
    [
        ImportError("corrupted cleanlab_tlm symbol"),
        ModuleNotFoundError("No module named 'internal_cleanlab_dep'", name="internal_cleanlab_dep"),
    ],
)
def test_cleanlab_evaluators_preserve_non_missing_sdk_import_errors(
    monkeypatch: pytest.MonkeyPatch,
    error: ImportError,
):
    bundle_pkg = _reload_cleanlab_without_sdk(monkeypatch)
    monkeypatch.delitem(sys.modules, "cleanlab_tlm", raising=False)
    real_import = builtins.__import__

    def fake_import(name, globals_=None, locals_=None, fromlist=(), level=0):
        if name == "cleanlab_tlm" or name.startswith("cleanlab_tlm."):
            raise error
        return real_import(name, globals_, locals_, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", fake_import)

    evaluator = bundle_pkg.CleanlabEvaluator().set(
        prompt="Q",
        response="A",
        api_key="test-key",  # pragma: allowlist secret
    )
    with pytest.raises(type(error)) as eval_exc:
        evaluator.get_score()
    assert eval_exc.value is error

    rag_evaluator = bundle_pkg.CleanlabRAGEvaluator().set(
        api_key="test-key",  # pragma: allowlist secret
        context="C",
        query="Q",
        response="A",
    )
    with pytest.raises(type(error)) as rag_exc:
        rag_evaluator.get_trust_score()
    assert rag_exc.value is error


def test_cleanlab_evaluators_execute_when_sdk_is_available(monkeypatch: pytest.MonkeyPatch):
    bundle_pkg = _reload_cleanlab_without_sdk(monkeypatch)
    fake_sdk = ModuleType("cleanlab_tlm")

    class FakeTLM:
        def __init__(self, *, api_key, options, quality_preset):
            self.api_key = api_key
            self.options = options
            self.quality_preset = quality_preset

        def get_trustworthiness_score(self, prompt, response):
            return {
                "trustworthiness_score": 0.91,
                "log": {"explanation": f"Verified {prompt} -> {response}"},
            }

    class FakeTrustworthyRAG:
        def __init__(self, *, api_key, quality_preset, options, evals):
            self.api_key = api_key
            self.quality_preset = quality_preset
            self.options = options
            self.evals = evals

        def score(self, *, query, context, response):
            assert (query, context, response) == ("Q", "Ctx", "A")
            return {
                "trustworthiness": {"score": 0.88, "log": {"explanation": "Grounded"}},
                "context_sufficiency": {"score": 0.95},
            }

    fake_sdk.TLM = FakeTLM
    fake_sdk.TrustworthyRAG = FakeTrustworthyRAG
    fake_sdk.get_default_evals = lambda: [
        SimpleNamespace(name="context_sufficiency"),
        SimpleNamespace(name="query_ease"),
    ]
    monkeypatch.setitem(sys.modules, "cleanlab_tlm", fake_sdk)

    evaluator = bundle_pkg.CleanlabEvaluator().set(
        system_prompt="Be concise",
        prompt="Q",
        response="A",
        api_key="test-key",  # pragma: allowlist secret
        model="gpt-4o-mini",
        quality_preset="medium",
    )
    assert evaluator.get_score() == pytest.approx(0.91)
    assert evaluator.get_explanation().text == "Verified Be concise\n\nQ -> A"

    rag_evaluator = bundle_pkg.CleanlabRAGEvaluator().set(
        api_key="test-key",  # pragma: allowlist secret
        model="gpt-4o-mini",
        quality_preset="medium",
        context="Ctx",
        query="Q",
        response="A",
        run_context_sufficiency=True,
    )
    assert rag_evaluator.get_trust_score() == pytest.approx(0.88)
    assert rag_evaluator.get_trust_explanation().text == "Grounded"
    assert rag_evaluator.get_other_scores() == {"context_sufficiency": 0.95}
    assert "Context Sufficiency: 0.950" in rag_evaluator.get_evaluation_summary().text


def test_consolidate_bundles_preserves_cleanlab_python_315_marker():
    spec = importlib.util.spec_from_file_location(
        "consolidate_bundles",
        REPO_ROOT / "scripts" / "migrate" / "consolidate_bundles.py",
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert module.PROVIDER_DEPS["cleanlab"] == ["cleanlab-tlm>=1.1.2,<2.0.0; python_version < '3.15'"]


@pytest.mark.skipif(
    sys.version_info >= (3, 15) or importlib.util.find_spec("cleanlab_tlm") is None,
    reason="Real cleanlab-tlm SDK is only supported and installed below Python 3.15",
)
def test_cleanlab_real_sdk_loaders_import_cleanlab_tlm_on_supported_python():
    from cleanlab_tlm import TLM, TrustworthyRAG, get_default_evals
    from lfx_bundles.cleanlab.cleanlab_evaluator import _load_tlm
    from lfx_bundles.cleanlab.cleanlab_rag_evaluator import _load_rag_sdk

    assert _load_tlm() is TLM
    loaded_rag, loaded_evals = _load_rag_sdk()
    assert loaded_rag is TrustworthyRAG
    assert loaded_evals is get_default_evals
    assert len(loaded_evals()) > 0
