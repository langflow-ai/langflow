from __future__ import annotations

import sys
from contextlib import suppress
from importlib import import_module
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest

_COMPONENT_MODULE = "lfx_bundles.assemblyai.assemblyai_list_transcripts"
_PARENT_MODULE = "lfx_bundles.assemblyai"
_COMPONENT_ATTRIBUTE = "assemblyai_list_transcripts"
_MISSING = object()

if TYPE_CHECKING:
    from collections.abc import Iterator
    from types import ModuleType
    from typing import Any


@pytest.fixture
def list_module() -> Iterator[ModuleType]:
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


def _component(list_module: ModuleType, **overrides: Any) -> Any:
    component = list_module.AssemblyAIListTranscripts()
    attributes: dict[str, Any] = {
        "api_key": "test-key",  # pragma: allowlist secret
        "limit": 20,
        "status_filter": "all",
        "created_on": None,
        "throttled_only": False,
    }
    attributes.update(overrides)
    component._attributes.update(attributes)
    return component


def _install_fake_aai(
    monkeypatch: pytest.MonkeyPatch,
    list_module: ModuleType,
    *,
    pages: list[Any] | None = None,
    list_error: Exception | None = None,
) -> dict[str, Any]:
    settings = SimpleNamespace(api_key=None)
    captured_params: list[Any] = []
    remaining_pages = list(pages or [])

    class _ListTranscriptParameters:
        def __init__(self) -> None:
            self.after_id = None
            self.before_id = None
            self.created_on = None
            self.limit = None
            self.status = None
            self.throttled_only = None

    class _Transcriber:
        def list_transcripts(self, params: Any) -> Any:
            captured_params.append(
                {
                    "limit": params.limit,
                    "status": params.status,
                    "created_on": params.created_on,
                    "before_id": params.before_id,
                    "throttled_only": params.throttled_only,
                }
            )
            if list_error is not None:
                raise list_error
            return remaining_pages.pop(0)

    monkeypatch.setattr(list_module.aai, "settings", settings)
    monkeypatch.setattr(list_module.aai, "ListTranscriptParameters", _ListTranscriptParameters)
    monkeypatch.setattr(list_module.aai, "Transcriber", _Transcriber)
    return {"settings": settings, "captured_params": captured_params}


class _ModelDumpItem:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def model_dump(self) -> dict[str, Any]:
        return dict(self._payload)


class _DictOnlyItem:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def dict(self) -> dict[str, Any]:
        return dict(self._payload)


@pytest.mark.parametrize(
    ("created_on_input", "expected_created_on"),
    [
        (" 2026-12-31 ", "2026-12-31"),
        (SimpleNamespace(text=" 2026-12-31 "), "2026-12-31"),
        (SimpleNamespace(text="   "), None),
        ("", None),
        (None, None),
    ],
    ids=["string", "message-object", "blank-message-text", "blank-string", "none"],
)
def test_lists_single_page_with_string_or_message_created_on(
    monkeypatch: pytest.MonkeyPatch,
    list_module: ModuleType,
    created_on_input: Any,
    expected_created_on: str | None,
) -> None:
    page = SimpleNamespace(
        transcripts=[
            _ModelDumpItem({"id": "tr-1", "status": "completed"}),
            _DictOnlyItem({"id": "tr-2", "status": "queued"}),
        ],
        page_details=SimpleNamespace(before_id_of_prev_url=None),
    )
    state = _install_fake_aai(monkeypatch, list_module, pages=[page])
    component = _component(
        list_module,
        api_key=" test-key ",
        limit=15,
        status_filter="completed",
        created_on=created_on_input,
        throttled_only=True,
    )

    result = component.list_transcripts()

    assert state["settings"].api_key == "test-key"
    assert state["captured_params"] == [
        {
            "limit": 15,
            "status": "completed",
            "created_on": expected_created_on,
            "before_id": None,
            "throttled_only": True,
        }
    ]
    assert [item.data for item in result] == [
        {"id": "tr-1", "status": "completed"},
        {"id": "tr-2", "status": "queued"},
    ]
    assert component.status == result


def test_limit_zero_paginates_and_stops_on_missing_details_or_repeated_cursor(
    monkeypatch: pytest.MonkeyPatch,
    list_module: ModuleType,
) -> None:
    pages = [
        SimpleNamespace(
            transcripts=[_ModelDumpItem({"id": "tr-1"})],
            page_details=SimpleNamespace(before_id_of_prev_url="cursor-1"),
        ),
        SimpleNamespace(
            transcripts=[_ModelDumpItem({"id": "tr-2"})],
            page_details=SimpleNamespace(before_id_of_prev_url="cursor-1"),
        ),
    ]
    state = _install_fake_aai(monkeypatch, list_module, pages=pages)
    component = _component(list_module, limit=0)

    result = component.list_transcripts()

    assert [item.data for item in result] == [{"id": "tr-1"}, {"id": "tr-2"}]
    assert state["captured_params"] == [
        {"limit": 100, "status": None, "created_on": None, "before_id": None, "throttled_only": None},
        {"limit": 100, "status": None, "created_on": None, "before_id": "cursor-1", "throttled_only": None},
    ]


def test_limit_zero_handles_none_page_details_and_none_transcripts(
    monkeypatch: pytest.MonkeyPatch,
    list_module: ModuleType,
) -> None:
    pages = [SimpleNamespace(transcripts=None, page_details=None)]
    _install_fake_aai(monkeypatch, list_module, pages=pages)
    component = _component(list_module, limit=0)

    result = component.list_transcripts()

    assert result == []
    assert component.status == []


@pytest.mark.parametrize(
    ("overrides", "expected_error"),
    [
        ({"api_key": "   "}, "AssemblyAI API key is required."),
        ({"api_key": None}, "AssemblyAI API key is required."),
        ({"limit": -1}, "Limit must be an integer between 0 and 200 (use 0 for all)."),
        ({"limit": 201}, "Limit must be an integer between 0 and 200 (use 0 for all)."),
        ({"limit": True}, "Limit must be an integer between 0 and 200 (use 0 for all)."),
        ({"status_filter": "bogus"}, "Unsupported Status Filter 'bogus'."),
        ({"status_filter": 123}, "Status Filter must be a valid status string."),
        ({"created_on": "2026/12/31"}, "Created On must be a valid date in YYYY-MM-DD format."),
        ({"created_on": "2026-02-30"}, "Created On must be a valid date in YYYY-MM-DD format."),
        ({"created_on": SimpleNamespace(text="not-a-date")}, "Created On must be a valid date in YYYY-MM-DD format."),
        ({"created_on": 12345}, "Created On must be a date string in YYYY-MM-DD format."),
    ],
    ids=[
        "blank-api-key",
        "none-api-key",
        "negative-limit",
        "over-max-limit",
        "bool-limit",
        "invalid-status-filter",
        "non-string-status-filter",
        "slash-created-on",
        "impossible-calendar-date",
        "invalid-message-created-on",
        "non-string-created-on",
    ],
)
def test_validation_errors_avoid_api_calls_and_settings_mutation(
    monkeypatch: pytest.MonkeyPatch,
    list_module: ModuleType,
    overrides: dict[str, Any],
    expected_error: str,
) -> None:
    state = _install_fake_aai(monkeypatch, list_module)
    component = _component(list_module, **overrides)

    result = component.list_transcripts()

    assert len(result) == 1
    assert result[0].data == {"error": expected_error}
    assert component.status == result
    assert state["captured_params"] == []
    assert state["settings"].api_key is None


def test_handles_list_transcripts_exception(
    monkeypatch: pytest.MonkeyPatch,
    list_module: ModuleType,
) -> None:
    _install_fake_aai(
        monkeypatch,
        list_module,
        list_error=RuntimeError("API unreachable"),
    )
    component = _component(list_module)

    result = component.list_transcripts()

    assert len(result) == 1
    assert result[0].data == {"error": "An error occurred: API unreachable"}
    assert component.status == result
