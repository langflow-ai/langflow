from __future__ import annotations

import json
from io import StringIO
from time import monotonic

from lfx.utils.constants import MESSAGE_SENDER_AI
from pydantic_core import from_json

MAX_PREVIEW_CHARS = 32_768
MAX_ACTIVE_MESSAGES = 8
MIN_STEP_CHARS = 8
STEP_DIVISOR = 4
SLOW_STREAM_STEP_CHARS = 1024
SLOW_STREAM_SECONDS = 1.5
JSON_WHITESPACE = " \t\n\r"
KEEP_PREVIEW = None
CLEAR_PREVIEW = ""


class PlaygroundJsonPreviews:
    def __init__(self) -> None:
        self._messages: dict[str, JsonPreviewStream] = {}

    def mirror(self, event_type: str, data: dict) -> dict:
        """On mirrored tokens, omit json_preview to keep it, send empty text to clear it, or send a new snapshot."""
        message_id = data.get("id")
        if not isinstance(message_id, str) or not message_id:
            return data

        if event_type == "add_message":
            properties = data.get("properties")
            partial = isinstance(properties, dict) and properties.get("state") == "partial"
            if not partial or data.get("sender") != MESSAGE_SENDER_AI:
                self._messages.pop(message_id, None)
            elif message_id not in self._messages and len(self._messages) < MAX_ACTIVE_MESSAGES:
                self._messages[message_id] = JsonPreviewStream()
        elif event_type in {"remove_message", "error"}:
            self._messages.pop(message_id, None)
        elif event_type == "token" and message_id in self._messages:
            preview = self._messages[message_id].update(data.get("chunk"))
            if preview is not KEEP_PREVIEW:
                return {**data, "json_preview": preview}
        return data


class JsonPreviewStream:
    def __init__(self) -> None:
        self._source: StringIO | None = StringIO()
        self._last_size = 0
        self._step = 0
        self._refresh_at = 0.0
        self._sent = False

    def update(self, chunk: str | None) -> str | None:
        if self._source is None:
            return KEEP_PREVIEW
        if not isinstance(chunk, str) or self._source.tell() + len(chunk) > MAX_PREVIEW_CHARS:
            return self._close()
        if not chunk:
            return KEEP_PREVIEW
        self._source.write(chunk)
        size = self._source.tell()
        added = size - self._last_size
        if added < self._step and (added < SLOW_STREAM_STEP_CHARS or monotonic() < self._refresh_at):
            return KEEP_PREVIEW
        text = self._source.getvalue().lstrip(JSON_WHITESPACE)
        if text and text[0] not in "{[":
            return self._close()
        preview = _render(text) if text else ""
        if preview is None:
            return self._close()
        self._last_size = size
        self._step = max(MIN_STEP_CHARS, max(size, len(preview)) // STEP_DIVISOR)
        self._refresh_at = monotonic() + SLOW_STREAM_SECONDS
        if preview in ("", "{}", "[]"):
            return KEEP_PREVIEW
        self._sent = True
        return preview

    def _close(self) -> str | None:
        self._source = None
        return CLEAR_PREVIEW if self._sent else KEEP_PREVIEW


def _render(text: str) -> str | None:
    try:
        value = from_json(text, allow_partial="trailing-strings", allow_inf_nan=False)
        if _has_text_after_value(text):
            return None
        output = StringIO()
        for part in json.JSONEncoder(indent=2, ensure_ascii=False, allow_nan=False).iterencode(value):
            if output.tell() + len(part) > MAX_PREVIEW_CHARS:
                return None
            output.write(part)
        return output.getvalue()
    except (ValueError, TypeError, RecursionError):
        return None


def _has_text_after_value(text: str) -> bool:
    try:
        _, end = json.JSONDecoder().raw_decode(text)
    except ValueError:
        return False
    return bool(text[end:].strip(JSON_WHITESPACE))
