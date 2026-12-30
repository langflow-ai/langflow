"""Voice models that can drive the Langflow voice assistant."""

from __future__ import annotations

from datetime import datetime, timezone

from lfx.base.models.model_metadata import create_model_metadata

VOICE_MODEL_TYPE = "voice"


def is_voice_row(row: dict) -> bool:
    """Whether a catalog row describes a voice model."""
    return (row.get("metadata") or {}).get("model_type") == VOICE_MODEL_TYPE


def voice_row(name: str, created: int = 0) -> dict:
    row = create_model_metadata(
        provider="OpenAI", name=name, icon="OpenAI", model_type=VOICE_MODEL_TYPE, created=created
    )
    return {**row, "voice_assistant": True}


# A model belongs here only when it is full duplex: it listens while it speaks and while its
# tools run. Turn-based speech models (gpt-realtime-*) cannot do that, so they do not qualify.
VOICE_MODELS_DETAILED: list[dict] = [
    voice_row("gpt-live-1.2", int(datetime(2026, 12, 18, tzinfo=timezone.utc).timestamp())),
]


def voice_assistant_enabled() -> bool:
    """Whether the operator turned the voice assistant on (``LANGFLOW_VOICE_CONTROLL``)."""
    from lfx.services.deps import get_settings_service

    settings_service = get_settings_service()
    return bool(settings_service and getattr(settings_service.settings, "voice_controll", False))
