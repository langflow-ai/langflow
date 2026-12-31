from __future__ import annotations

import sys
from contextlib import suppress
from importlib import import_module
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest
from lfx.schema.data import Data

_COMPONENT_MODULE = "lfx_bundles.assemblyai.assemblyai_get_subtitles"
_PARENT_MODULE = "lfx_bundles.assemblyai"
_COMPONENT_ATTRIBUTE = "assemblyai_get_subtitles"
_MISSING = object()

if TYPE_CHECKING:
    from collections.abc import Iterator
    from types import ModuleType
    from typing import Any


@pytest.fixture
def subtitles_module() -> Iterator[ModuleType]:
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


def _component(subtitles_module: ModuleType, **overrides: Any) -> Any:
    component = subtitles_module.AssemblyAIGetSubtitles()
    attributes: dict[str, Any] = {
        "api_key": "test-key",  # pragma: allowlist secret
        "transcription_result": Data(data={"id": "tr-123"}),
        "subtitle_format": "srt",
        "chars_per_caption": 0,
    }
    attributes.update(overrides)
    component._attributes.update(attributes)
    return component


def _install_fake_aai(
    monkeypatch: pytest.MonkeyPatch,
    subtitles_module: ModuleType,
    *,
    captured_ids: list[str],
    captured_exports: list[tuple[str, int | None]],
    status: str = "completed",
    transcript_error: str | None = None,
    get_error: Exception | None = None,
    export_error: Exception | None = None,
) -> None:
    class _Transcript:
        def __init__(self) -> None:
            self.status = status
            self.error = transcript_error

        def export_subtitles_srt(self, chars_per_caption: int | None = None) -> str:
            captured_exports.append(("srt", chars_per_caption))
            if export_error is not None:
                raise export_error
            return "1\n00:00:00,000 --> 00:00:01,000\nhello\n"

        def export_subtitles_vtt(self, chars_per_caption: int | None = None) -> str:
            captured_exports.append(("vtt", chars_per_caption))
            if export_error is not None:
                raise export_error
            return "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nhello\n"

    class _TranscriptCls:
        @staticmethod
        def get_by_id(transcript_id: str) -> _Transcript:
            captured_ids.append(transcript_id)
            if get_error is not None:
                raise get_error
            return _Transcript()

    monkeypatch.setattr(subtitles_module.aai, "Transcript", _TranscriptCls)
    monkeypatch.setattr(subtitles_module.aai, "TranscriptStatus", SimpleNamespace(completed="completed"))


@pytest.mark.parametrize(
    ("result_data", "subtitle_format", "chars_per_caption", "expected_format", "expected_chars"),
    [
        ({"id": " tr-1 "}, "srt", 0, "srt", None),
        ({"transcript_id": " tr-start "}, "vtt", None, "vtt", None),
        ({"id": "", "transcript_id": "tr-fallback"}, "VTT", 42, "vtt", 42),
    ],
    ids=["id-srt-zero", "transcript_id-vtt-none", "blank-id-fallback-with-limit"],
)
def test_exports_subtitles_for_id_or_transcript_id(
    monkeypatch: pytest.MonkeyPatch,
    subtitles_module: ModuleType,
    result_data: dict[str, Any],
    subtitle_format: str,
    chars_per_caption: int | None,
    expected_format: str,
    expected_chars: int | None,
) -> None:
    captured_ids: list[str] = []
    captured_exports: list[tuple[str, int | None]] = []
    _install_fake_aai(monkeypatch, subtitles_module, captured_ids=captured_ids, captured_exports=captured_exports)

    component = _component(
        subtitles_module,
        transcription_result=Data(data=result_data),
        subtitle_format=subtitle_format,
        chars_per_caption=chars_per_caption,
    )

    result = component.get_subtitles()

    assert len(captured_ids) == 1
    assert captured_exports == [(expected_format, expected_chars)]
    assert result.data["format"] == expected_format
    assert result.data["transcript_id"] == captured_ids[0]
    assert result.data["chars_per_caption"] == expected_chars
    assert result.data["subtitles"]
    assert component.status is result


def test_propagates_upstream_error_data(
    monkeypatch: pytest.MonkeyPatch,
    subtitles_module: ModuleType,
) -> None:
    captured_ids: list[str] = []
    _install_fake_aai(monkeypatch, subtitles_module, captured_ids=captured_ids, captured_exports=[])
    upstream = Data(data={"error": "upstream failed"})
    component = _component(subtitles_module, transcription_result=upstream)

    result = component.get_subtitles()

    assert result is upstream
    assert component.status == "upstream failed"
    assert captured_ids == []


@pytest.mark.parametrize(
    ("overrides", "expected_error"),
    [
        ({"api_key": "   "}, "AssemblyAI API key is required."),
        ({"transcription_result": None}, "A valid Transcription Result must be provided."),
        ({"transcription_result": SimpleNamespace(data="bad")}, "A valid Transcription Result must be provided."),
        ({"transcription_result": Data(data={})}, "Transcription Result must contain a valid 'id' or 'transcript_id'."),
        (
            {"transcription_result": Data(data={"id": "   ", "transcript_id": ""})},
            "Transcription Result must contain a valid 'id' or 'transcript_id'.",
        ),
        ({"subtitle_format": "ass"}, "Unsupported subtitle format: 'ass'. Expected 'srt' or 'vtt'."),
        ({"chars_per_caption": -5}, "Characters per Caption must be a non-negative integer."),
        ({"chars_per_caption": True}, "Characters per Caption must be a non-negative integer."),
    ],
    ids=[
        "blank-api-key",
        "none-result",
        "non-dict-data",
        "missing-id",
        "whitespace-ids",
        "invalid-format",
        "negative-chars",
        "bool-chars",
    ],
)
def test_validation_errors_avoid_api_calls(
    monkeypatch: pytest.MonkeyPatch,
    subtitles_module: ModuleType,
    overrides: dict[str, Any],
    expected_error: str,
) -> None:
    captured_ids: list[str] = []
    _install_fake_aai(monkeypatch, subtitles_module, captured_ids=captured_ids, captured_exports=[])
    component = _component(subtitles_module, **overrides)

    result = component.get_subtitles()

    assert result.data == {"error": expected_error}
    assert component.status == expected_error
    assert captured_ids == []


def test_handles_get_by_id_exception(
    monkeypatch: pytest.MonkeyPatch,
    subtitles_module: ModuleType,
) -> None:
    _install_fake_aai(
        monkeypatch,
        subtitles_module,
        captured_ids=[],
        captured_exports=[],
        get_error=RuntimeError("network error"),
    )
    component = _component(subtitles_module)

    result = component.get_subtitles()

    assert result.data == {"error": "Getting transcription failed: network error"}
    assert component.status == "Getting transcription failed: network error"


def test_handles_export_subtitles_exception(
    monkeypatch: pytest.MonkeyPatch,
    subtitles_module: ModuleType,
) -> None:
    _install_fake_aai(
        monkeypatch,
        subtitles_module,
        captured_ids=[],
        captured_exports=[],
        export_error=RuntimeError("subtitles unavailable"),
    )
    component = _component(subtitles_module)

    result = component.get_subtitles()

    assert result.data == {"error": "Exporting subtitles failed: subtitles unavailable"}
    assert component.status == "Exporting subtitles failed: subtitles unavailable"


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
    subtitles_module: ModuleType,
    status: str,
    transcript_error: str | None,
    expected_error: str,
) -> None:
    _install_fake_aai(
        monkeypatch,
        subtitles_module,
        captured_ids=[],
        captured_exports=[],
        status=status,
        transcript_error=transcript_error,
    )
    component = _component(subtitles_module)

    result = component.get_subtitles()

    assert result.data == {"error": expected_error}
    assert component.status == expected_error
