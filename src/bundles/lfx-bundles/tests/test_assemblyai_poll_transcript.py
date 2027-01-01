from __future__ import annotations

import sys
from contextlib import suppress
from importlib import import_module
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest
from lfx.schema.data import Data

_COMPONENT_MODULE = "lfx_bundles.assemblyai.assemblyai_poll_transcript"
_PARENT_MODULE = "lfx_bundles.assemblyai"
_COMPONENT_ATTRIBUTE = "assemblyai_poll_transcript"
_MISSING = object()

if TYPE_CHECKING:
    from collections.abc import Iterator
    from types import ModuleType
    from typing import Any


@pytest.fixture
def poll_module() -> Iterator[ModuleType]:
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


def _component(poll_module: ModuleType, **overrides: Any) -> Any:
    component = poll_module.AssemblyAITranscriptionJobPoller()
    attributes: dict[str, Any] = {
        "api_key": "test-key",  # pragma: allowlist secret
        "transcript_id": Data(data={"transcript_id": "tr-123"}),
        "polling_interval": 3.0,
    }
    attributes.update(overrides)
    component._attributes.update(attributes)
    return component


def _install_fake_aai(
    monkeypatch: pytest.MonkeyPatch,
    poll_module: ModuleType,
    *,
    captured_ids: list[str],
    status: str = "completed",
    transcript_error: str | None = None,
    json_response: Any = None,
    get_error: Exception | None = None,
) -> dict[str, Any]:
    settings = SimpleNamespace(api_key=None, polling_interval=None)
    if json_response is None and status == "completed":
        json_response = {"id": "tr-123", "text": "Hello world", "utterances": None, "status": "completed"}

    class _Transcript:
        def __init__(self) -> None:
            self.status = status
            self.error = transcript_error
            self.json_response = json_response

    class _TranscriptCls:
        @staticmethod
        def get_by_id(transcript_id: str) -> _Transcript:
            captured_ids.append(transcript_id)
            if get_error is not None:
                raise get_error
            return _Transcript()

    monkeypatch.setattr(poll_module.aai, "settings", settings)
    monkeypatch.setattr(poll_module.aai, "Transcript", _TranscriptCls)
    monkeypatch.setattr(poll_module.aai, "TranscriptStatus", SimpleNamespace(completed="completed"))
    return {"settings": settings, "json_response": json_response}


@pytest.mark.parametrize(
    ("input_data", "expected_id"),
    [
        ({"transcript_id": " tr-1 "}, "tr-1"),
        ({"id": " tr-2 "}, "tr-2"),
        ({"transcript_id": "  ", "id": "tr-fallback"}, "tr-fallback"),
    ],
    ids=["transcript_id", "id-fallback", "blank-transcript_id-uses-id"],
)
def test_polls_completed_transcript_and_preserves_json_response(
    monkeypatch: pytest.MonkeyPatch,
    poll_module: ModuleType,
    input_data: dict[str, Any],
    expected_id: str,
) -> None:
    captured_ids: list[str] = []
    original_payload = {
        "id": expected_id,
        "text": "Hello world",
        "utterances": [{"text": "Hello world", "speaker": "A"}],
        "audio_duration": 12,
    }
    state = _install_fake_aai(
        monkeypatch,
        poll_module,
        captured_ids=captured_ids,
        json_response=original_payload,
    )
    component = _component(poll_module, api_key=" test-key ", transcript_id=Data(data=input_data), polling_interval=5)

    result = component.poll_transcription_job()

    assert captured_ids == [expected_id]
    assert state["settings"].api_key == "test-key"
    assert state["settings"].polling_interval == 5.0
    assert list(result.data.keys())[:4] == ["text", "utterances", "id", "audio_duration"]
    assert result.data["id"] == expected_id
    assert result.data["text"] == "Hello world"
    assert original_payload == {
        "id": expected_id,
        "text": "Hello world",
        "utterances": [{"text": "Hello world", "speaker": "A"}],
        "audio_duration": 12,
    }
    assert component.status is result


def test_propagates_upstream_error_data(
    monkeypatch: pytest.MonkeyPatch,
    poll_module: ModuleType,
) -> None:
    captured_ids: list[str] = []
    _install_fake_aai(monkeypatch, poll_module, captured_ids=captured_ids)
    upstream = Data(data={"error": "upstream failed"})
    component = _component(poll_module, transcript_id=upstream)

    result = component.poll_transcription_job()

    assert result is upstream
    assert component.status == "upstream failed"
    assert captured_ids == []


@pytest.mark.parametrize(
    ("overrides", "expected_error"),
    [
        ({"api_key": "   "}, "AssemblyAI API key is required."),
        ({"api_key": None}, "AssemblyAI API key is required."),
        ({"transcript_id": None}, "A valid Transcript ID data object must be provided."),
        ({"transcript_id": SimpleNamespace(data="bad")}, "A valid Transcript ID data object must be provided."),
        ({"transcript_id": Data(data={})}, "Transcript ID data must contain a valid 'transcript_id' or 'id'."),
        (
            {"transcript_id": Data(data={"transcript_id": "   ", "id": ""})},
            "Transcript ID data must contain a valid 'transcript_id' or 'id'.",
        ),
        ({"polling_interval": 0}, "Polling Interval must be a positive number."),
        ({"polling_interval": -1.5}, "Polling Interval must be a positive number."),
        ({"polling_interval": float("nan")}, "Polling Interval must be a positive number."),
        ({"polling_interval": float("inf")}, "Polling Interval must be a positive number."),
        ({"polling_interval": True}, "Polling Interval must be a positive number."),
    ],
    ids=[
        "blank-api-key",
        "none-api-key",
        "none-transcript-data",
        "non-dict-data",
        "missing-id",
        "whitespace-ids",
        "zero-polling-interval",
        "negative-polling-interval",
        "nan-polling-interval",
        "inf-polling-interval",
        "bool-polling-interval",
    ],
)
def test_validation_errors_avoid_api_calls_and_settings_mutation(
    monkeypatch: pytest.MonkeyPatch,
    poll_module: ModuleType,
    overrides: dict[str, Any],
    expected_error: str,
) -> None:
    captured_ids: list[str] = []
    state = _install_fake_aai(monkeypatch, poll_module, captured_ids=captured_ids)
    component = _component(poll_module, **overrides)

    result = component.poll_transcription_job()

    assert result.data == {"error": expected_error}
    assert component.status == expected_error
    assert captured_ids == []
    assert state["settings"].api_key is None
    assert state["settings"].polling_interval is None


def test_handles_get_by_id_exception(
    monkeypatch: pytest.MonkeyPatch,
    poll_module: ModuleType,
) -> None:
    _install_fake_aai(
        monkeypatch,
        poll_module,
        captured_ids=[],
        get_error=RuntimeError("network error"),
    )
    component = _component(poll_module)

    result = component.poll_transcription_job()

    assert result.data == {"error": "Getting transcription failed: network error"}
    assert component.status == "Getting transcription failed: network error"


def test_handles_invalid_completed_json_response(
    monkeypatch: pytest.MonkeyPatch,
    poll_module: ModuleType,
) -> None:
    _install_fake_aai(
        monkeypatch,
        poll_module,
        captured_ids=[],
        status="completed",
        json_response="not-a-dict",
    )
    component = _component(poll_module)

    result = component.poll_transcription_job()

    assert result.data == {"error": "Transcription completed, but response payload was invalid."}
    assert component.status == "Transcription completed, but response payload was invalid."


@pytest.mark.parametrize(
    ("status", "transcript_error", "expected_error"),
    [
        ("error", "audio unreadable", "audio unreadable"),
        ("processing", None, "Transcription ended with status: processing"),
    ],
    ids=["explicit-error", "non-completed-without-error"],
)
def test_non_completed_transcript_returns_non_empty_error(
    monkeypatch: pytest.MonkeyPatch,
    poll_module: ModuleType,
    status: str,
    transcript_error: str | None,
    expected_error: str,
) -> None:
    _install_fake_aai(
        monkeypatch,
        poll_module,
        captured_ids=[],
        status=status,
        transcript_error=transcript_error,
    )
    component = _component(poll_module)

    result = component.poll_transcription_job()

    assert result.data == {"error": expected_error}
    assert component.status == expected_error
