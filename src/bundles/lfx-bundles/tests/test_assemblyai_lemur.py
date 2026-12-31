from __future__ import annotations

import sys
from contextlib import suppress
from importlib import import_module
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest
from lfx.schema.data import Data

_COMPONENT_MODULE = "lfx_bundles.assemblyai.assemblyai_lemur"
_PARENT_MODULE = "lfx_bundles.assemblyai"
_COMPONENT_ATTRIBUTE = "assemblyai_lemur"
_MISSING = object()

if TYPE_CHECKING:
    import builtins
    from collections.abc import Iterator
    from types import ModuleType
    from typing import Any


@pytest.fixture
def lemur_module() -> Iterator[ModuleType]:
    parent_module = import_module(_PARENT_MODULE)
    previous_assemblyai = sys.modules.get("assemblyai")
    previous_component_module = sys.modules.pop(_COMPONENT_MODULE, None)
    previous_component_attribute = getattr(parent_module, _COMPONENT_ATTRIBUTE, _MISSING)
    sys.modules["assemblyai"] = MagicMock()
    try:
        yield import_module(_COMPONENT_MODULE)
    finally:
        if previous_assemblyai is None:
            sys.modules.pop("assemblyai", None)
        else:
            sys.modules["assemblyai"] = previous_assemblyai
        if previous_component_module is None:
            sys.modules.pop(_COMPONENT_MODULE, None)
        else:
            sys.modules[_COMPONENT_MODULE] = previous_component_module
        if previous_component_attribute is _MISSING:
            with suppress(AttributeError):
                delattr(parent_module, _COMPONENT_ATTRIBUTE)
        else:
            setattr(parent_module, _COMPONENT_ATTRIBUTE, previous_component_attribute)


class _LemurResult:
    def __init__(self, payload: builtins.dict[str, Any]) -> None:
        self._payload = payload

    def dict(self) -> builtins.dict[str, Any]:
        return dict(self._payload)


def _component(lemur_module: ModuleType, **overrides: Any) -> Any:
    component = lemur_module.AssemblyAILeMUR()
    attributes: dict[str, Any] = {
        "api_key": "test-key",  # pragma: allowlist secret
        "transcription_result": None,
        "prompt": "Summarize",
        "final_model": "claude3_5_sonnet",
        "temperature": 0.0,
        "max_output_size": 2000,
        "endpoint": "task",
        "questions": "",
        "transcript_ids": "",
    }
    attributes.update(overrides)
    component._attributes.update(attributes)
    return component


def _install_fake_aai(
    monkeypatch: pytest.MonkeyPatch,
    lemur_module: ModuleType,
    *,
    captured_ids: list[list[str]],
    captured_calls: list[tuple[str, dict[str, Any]]],
    wait_error: Exception | None = None,
) -> None:
    class _LemurClient:
        def task(self, **kwargs: Any) -> _LemurResult:
            captured_calls.append(("task", kwargs))
            return _LemurResult({"response": "task-ok"})

        def summarize(self, **kwargs: Any) -> _LemurResult:
            captured_calls.append(("summary", kwargs))
            return _LemurResult({"response": "summary-ok"})

        def question(self, **kwargs: Any) -> _LemurResult:
            captured_calls.append(("question-answer", kwargs))
            return _LemurResult({"response": "qa-ok"})

    class _TranscriptGroup:
        def __init__(self, *, transcript_ids: list[str]) -> None:
            captured_ids.append(list(transcript_ids))
            self.transcripts = [SimpleNamespace(status="completed", error=None)]
            self.lemur = _LemurClient()

        def wait_for_completion(self, *, return_failures: bool = False) -> tuple[_TranscriptGroup, list[Any]]:
            del return_failures
            if wait_error is not None:
                raise wait_error
            return self, []

    monkeypatch.setattr(lemur_module.aai, "TranscriptGroup", _TranscriptGroup)
    monkeypatch.setattr(lemur_module.aai, "TranscriptStatus", SimpleNamespace(error="error"))
    monkeypatch.setattr(
        lemur_module.aai,
        "LemurModel",
        SimpleNamespace(
            claude3_5_sonnet="anthropic/claude-3-5-sonnet",
            claude3_opus="anthropic/claude-3-opus",
            claude3_haiku="anthropic/claude-3-haiku",
            claude3_sonnet="anthropic/claude-3-sonnet",
        ),
    )
    monkeypatch.setattr(lemur_module.aai, "LemurQuestion", lambda *, question: SimpleNamespace(question=question))


def test_transcription_result_and_prompt_inputs_are_optional(lemur_module: ModuleType) -> None:
    inputs_by_name = {field.name: field for field in lemur_module.AssemblyAILeMUR.inputs}
    assert inputs_by_name["transcription_result"].required is False
    assert inputs_by_name["prompt"].required is False


def test_transcript_ids_override_transcription_result_and_trim_empty_items(
    monkeypatch: pytest.MonkeyPatch,
    lemur_module: ModuleType,
) -> None:
    captured_ids: list[list[str]] = []
    captured_calls: list[tuple[str, dict[str, Any]]] = []
    _install_fake_aai(monkeypatch, lemur_module, captured_ids=captured_ids, captured_calls=captured_calls)

    component = _component(
        lemur_module,
        transcription_result=Data(data={"id": "from-result", "error": "stale error"}),
        transcript_ids=" tr-1 , , tr-2 , ",
        prompt="  Summarize this  ",
    )

    result = component.run_lemur()

    assert captured_ids == [["tr-1", "tr-2"]]
    assert captured_calls[0][0] == "task"
    assert captured_calls[0][1]["prompt"] == "Summarize this"
    assert result.data == {"response": "task-ok"}


def test_uses_transcription_result_id_when_transcript_ids_blank(
    monkeypatch: pytest.MonkeyPatch,
    lemur_module: ModuleType,
) -> None:
    captured_ids: list[list[str]] = []
    captured_calls: list[tuple[str, dict[str, Any]]] = []
    _install_fake_aai(monkeypatch, lemur_module, captured_ids=captured_ids, captured_calls=captured_calls)

    component = _component(
        lemur_module,
        transcription_result=Data(data={"id": " tr-from-result "}),
        transcript_ids="   ",
        endpoint="summary",
        prompt="",
    )

    result = component.run_lemur()

    assert captured_ids == [["tr-from-result"]]
    assert captured_calls[0][0] == "summary"
    assert result.data == {"response": "summary-ok"}


def test_propagates_transcription_result_error_when_transcript_ids_not_provided(lemur_module: ModuleType) -> None:
    upstream_error = Data(data={"error": "transcription failed"})
    component = _component(lemur_module, transcription_result=upstream_error, prompt="Summarize")

    result = component.run_lemur()

    assert result is upstream_error
    assert component.status == "transcription failed"


def test_question_answer_trims_and_skips_empty_questions(
    monkeypatch: pytest.MonkeyPatch,
    lemur_module: ModuleType,
) -> None:
    captured_ids: list[list[str]] = []
    captured_calls: list[tuple[str, dict[str, Any]]] = []
    _install_fake_aai(monkeypatch, lemur_module, captured_ids=captured_ids, captured_calls=captured_calls)

    component = _component(
        lemur_module,
        transcript_ids="tr-1",
        endpoint="question-answer",
        questions=" Who spoke? , , What was decided? , ",
    )

    result = component.run_lemur()

    assert result.data == {"response": "qa-ok"}
    sent_questions = [q.question for q in captured_calls[0][1]["questions"]]
    assert sent_questions == ["Who spoke?", "What was decided?"]


@pytest.mark.parametrize(
    ("overrides", "expected_error"),
    [
        (
            {"transcription_result": None, "transcript_ids": "  "},
            "Either a Transcription Result or Transcript IDs must be provided",
        ),
        (
            {"transcription_result": None, "transcript_ids": " , , "},
            "Either a valid Transcription Result or valid Transcript IDs must be provided",
        ),
        (
            {"transcription_result": Data(data={}), "transcript_ids": ""},
            "Either a valid Transcription Result or valid Transcript IDs must be provided",
        ),
        (
            {"transcript_ids": "tr-1", "endpoint": "task", "prompt": "   "},
            "No prompt specified",
        ),
        (
            {"transcript_ids": "tr-1", "endpoint": "question-answer", "questions": " ,  "},
            "No Questions were provided for the question-answer endpoint",
        ),
    ],
    ids=["missing-both", "comma-only-ids", "missing-id-in-result", "blank-prompt", "blank-questions"],
)
def test_validation_errors(
    lemur_module: ModuleType,
    overrides: dict[str, Any],
    expected_error: str,
) -> None:
    component = _component(lemur_module, **overrides)

    result = component.run_lemur()

    assert result.data == {"error": expected_error}


def test_wait_for_completion_exception_returns_error_data(
    monkeypatch: pytest.MonkeyPatch,
    lemur_module: ModuleType,
) -> None:
    captured_ids: list[list[str]] = []
    captured_calls: list[tuple[str, dict[str, Any]]] = []
    _install_fake_aai(
        monkeypatch,
        lemur_module,
        captured_ids=captured_ids,
        captured_calls=captured_calls,
        wait_error=RuntimeError("network timeout"),
    )

    component = _component(lemur_module, transcript_ids="tr-1", prompt="Summarize")

    result = component.run_lemur()

    assert result.data == {"error": "Getting transcriptions failed: network timeout"}
