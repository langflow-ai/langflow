"""Tests for the Docling child script and the dependencies it needs."""

import io
import json
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock

import pytest
import tomllib
from lfx_docling.components.docling.docling_inline import DoclingInlineComponent
from packaging.requirements import Requirement


def _run_child(monkeypatch, capsys, *, ocr_engine: str, pipeline: str = "standard", onnxruntime: bool) -> dict:
    """Run the child script in this process, with Docling stubbed and no files to convert."""
    for name in (
        "docling",
        "docling.datamodel",
        "docling.datamodel.base_models",
        "docling.datamodel.pipeline_options",
        "docling.document_converter",
        "docling.models",
        "docling.models.factories",
        "docling.pipeline",
        "docling.pipeline.vlm_pipeline",
        "docling.datamodel.vlm_model_specs",
    ):
        module = ModuleType(name)
        module.__getattr__ = lambda _attr: MagicMock()
        monkeypatch.setitem(sys.modules, name, module)
    config = {
        "file_paths": [],
        "pipeline": pipeline,
        "ocr_engine": ocr_engine,
        "do_picture_classification": False,
    }
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(config)))
    namespace = {"__name__": "docling_child"}
    exec(compile(DoclingInlineComponent._CHILD_SCRIPT, "docling_child", "exec"), namespace)  # noqa: S102
    namespace["find_spec"] = lambda _name: object() if onnxruntime else None
    namespace["main"]()
    return json.loads(capsys.readouterr().out)


def test_rapidocr_without_onnxruntime_reports_an_error(monkeypatch, capsys):
    payload = _run_child(monkeypatch, capsys, ocr_engine="rapidocr", onnxruntime=False)

    assert payload["ok"] is False
    # The parent raises ImportError for messages that say "not installed".
    assert "onnxruntime, which is not installed" in payload["error"]


@pytest.mark.parametrize(
    ("ocr_engine", "pipeline", "onnxruntime"),
    [
        ("rapidocr", "standard", True),
        ("tesserocr", "standard", False),
        ("None", "standard", False),
        ("rapidocr", "vlm", False),
    ],
)
def test_other_ocr_choices_do_not_need_onnxruntime(monkeypatch, capsys, ocr_engine, pipeline, onnxruntime):
    payload = _run_child(monkeypatch, capsys, ocr_engine=ocr_engine, pipeline=pipeline, onnxruntime=onnxruntime)

    assert payload == {"ok": True, "results": []}


@pytest.mark.parametrize(("python_version", "installed"), [("3.12", True), ("3.14", True), ("3.15", False)])
def test_local_extra_omits_rapidocr_onnxruntime_on_python_315(python_version, installed):
    project = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())["project"]
    [requirement] = [
        parsed
        for value in project["optional-dependencies"]["local"]
        if (parsed := Requirement(value)).name == "rapidocr-onnxruntime"
    ]

    assert requirement.marker.evaluate({"python_version": python_version}) is installed
