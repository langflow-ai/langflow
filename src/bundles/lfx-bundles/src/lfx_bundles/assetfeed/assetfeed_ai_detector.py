"""Estimate the share of AI-written text with the AssetFeed AI detector."""

from __future__ import annotations

from typing import Any

from lfx.custom.custom_component.component import Component
from lfx.io import FloatInput, MultilineInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data

from lfx_bundles.assetfeed.assetfeed_common import (
    AI_DETECTOR_URL,
    API_KEY_DISPLAY_NAME,
    API_KEY_INFO,
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    AssetFeedAPIError,
    assetfeed_post,
    timeout_seconds,
)

_STATUS_MESSAGES = {
    "too_short": "The text is too short. The detector needs at least 50 words.",
    "unsupported_language": "The detector supports English text only.",
}
_SEGMENT_KEYS = ("paragraphs", "words", "score", "verdict")


class AssetFeedAIDetectorComponent(Component):
    """Score an English text and return the AI-written share plus per-segment scores."""

    display_name = "AssetFeed AI Detector"
    description = "Estimate the AI-written share of an English text of 50 words or more."
    documentation = DOCUMENTATION_URL
    icon = "AssetFeed"
    name = "AssetFeedAIDetector"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name=API_KEY_DISPLAY_NAME,
            info=API_KEY_INFO,
            required=True,
        ),
        MultilineInput(
            name="text",
            display_name="Text",
            info="English text of at least 50 words. Each line is scored as a paragraph.",
            required=True,
            tool_mode=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for the response.",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Result", name="result", method="detect_ai_text"),
    ]

    def detect_ai_text(self) -> Data:
        """Return ``ai_fraction``, ``unsure_fraction``, ``verdict``, ``words`` and ``segments``."""
        text = str(self.text or "")
        if not text.strip():
            return self._error("Enter text to check.")
        try:
            body = assetfeed_post(
                AI_DETECTOR_URL,
                api_key=self.api_key,
                payload={"text": text},
                timeout=timeout_seconds(self.timeout),
            )
            result = body.get("data")
            if not isinstance(result, dict) or "status" not in result:
                msg = "AssetFeed API returned a detector response without a result."
                raise AssetFeedAPIError(msg)
        except AssetFeedAPIError as exc:
            logger.error(str(exc))
            return self._error(str(exc))

        status = str(result.get("status"))
        if status != "ok":
            message = _STATUS_MESSAGES.get(status, f"The detector could not score this text ({status}).")
            return self._error(message, status=status, words=result.get("words"))

        data = {
            "status": status,
            "ai_fraction": result.get("ai_fraction"),
            "unsure_fraction": result.get("unsure_fraction"),
            "verdict": result.get("verdict"),
            "words": result.get("words"),
            "segments": _segments(result.get("windows")),
            "detector_version": result.get("detector_version"),
        }
        output = Data(text=_summary(data), data=data)
        self.status = output
        return output

    def _error(self, message: str, **extra: Any) -> Data:
        self.status = message
        return Data(text=message, data={"error": message, **{k: v for k, v in extra.items() if v is not None}})


def _segments(windows: Any) -> list[dict[str, Any]]:
    """Keep the public fields of each scored window: paragraph indexes, words, score and verdict."""
    if not isinstance(windows, list):
        return []
    return [{key: window.get(key) for key in _SEGMENT_KEYS} for window in windows if isinstance(window, dict)]


def _summary(data: dict[str, Any]) -> str:
    fraction = data.get("ai_fraction")
    share = f"{float(fraction):.0%}" if isinstance(fraction, (int, float)) else "unknown"
    return f"AI-written share: {share}. Verdict: {data.get('verdict')}."
