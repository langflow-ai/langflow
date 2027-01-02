from __future__ import annotations

import datetime
import re
from typing import Any

import assemblyai as aai
from lfx.custom.custom_component.component import Component
from lfx.io import BoolInput, DropdownInput, IntInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data

_VALID_STATUS_FILTERS = frozenset({"queued", "processing", "completed", "error"})
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MAX_PAGE_LIMIT = 200
_ALL_PAGES_BATCH_LIMIT = 100


class AssemblyAIListTranscripts(Component):
    display_name = "AssemblyAI List Transcripts"
    description = "Retrieve a list of transcripts from AssemblyAI with filtering options"
    documentation = "https://www.assemblyai.com/docs"
    icon = "AssemblyAI"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Assembly API Key",
            info="Your AssemblyAI API key. You can get one from https://www.assemblyai.com/",
            required=True,
        ),
        IntInput(
            name="limit",
            display_name="Limit",
            info="Maximum number of transcripts to retrieve (default: 20, use 0 for all)",
            value=20,
        ),
        DropdownInput(
            name="status_filter",
            display_name="Status Filter",
            options=["all", "queued", "processing", "completed", "error"],
            value="all",
            info="Filter by transcript status",
            advanced=True,
        ),
        MessageTextInput(
            name="created_on",
            display_name="Created On",
            info="Only get transcripts created on this date (YYYY-MM-DD)",
            advanced=True,
        ),
        BoolInput(
            name="throttled_only",
            display_name="Throttled Only",
            info="Only get throttled transcripts, overrides the status filter",
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Transcript List", name="transcript_list", method="list_transcripts"),
    ]

    def _error_result(self, error: str) -> list[Data]:
        error_data = Data(data={"error": error})
        self.status = [error_data]
        return [error_data]

    def _resolve_created_on(self) -> str | None:
        raw_created_on = self.created_on
        if raw_created_on is None:
            return None
        if isinstance(raw_created_on, str):
            value = raw_created_on.strip()
        elif hasattr(raw_created_on, "text"):
            raw_text = raw_created_on.text
            if raw_text is None:
                return None
            if not isinstance(raw_text, str):
                msg = "Created On must be a date string in YYYY-MM-DD format."
                raise TypeError(msg)
            value = raw_text.strip()
        else:
            msg = "Created On must be a date string in YYYY-MM-DD format."
            raise TypeError(msg)

        if not value:
            return None
        if not _DATE_RE.fullmatch(value):
            msg = "Created On must be a valid date in YYYY-MM-DD format."
            raise ValueError(msg)
        try:
            datetime.date.fromisoformat(value)
        except ValueError as exc:
            msg = "Created On must be a valid date in YYYY-MM-DD format."
            raise ValueError(msg) from exc
        return value

    @staticmethod
    def _convert_page_to_data_list(page: Any) -> list[Data]:
        items = getattr(page, "transcripts", None) or []
        results: list[Data] = []
        for item in items:
            if isinstance(item, dict):
                payload = item
            elif callable(getattr(item, "model_dump", None)):
                payload = item.model_dump()
            else:
                payload = item.dict()
            results.append(Data(**payload))
        return results

    def list_transcripts(self) -> list[Data]:
        api_key = self.api_key.strip() if isinstance(self.api_key, str) else ""
        if not api_key:
            return self._error_result("AssemblyAI API key is required.")

        limit = self.limit
        if limit is not None and (
            isinstance(limit, bool) or not isinstance(limit, int) or limit < 0 or limit > _MAX_PAGE_LIMIT
        ):
            return self._error_result(f"Limit must be an integer between 0 and {_MAX_PAGE_LIMIT} (use 0 for all).")

        if self.status_filter is None:
            status_filter = "all"
        elif isinstance(self.status_filter, str):
            status_filter = self.status_filter.strip() or "all"
        else:
            return self._error_result("Status Filter must be a valid status string.")

        if status_filter != "all" and status_filter not in _VALID_STATUS_FILTERS:
            return self._error_result(f"Unsupported Status Filter '{status_filter}'.")

        try:
            created_on = self._resolve_created_on()
        except (TypeError, ValueError) as exc:
            return self._error_result(str(exc))

        params = aai.ListTranscriptParameters()
        if limit is not None and limit > 0:
            params.limit = limit
        if status_filter != "all":
            params.status = status_filter
        if created_on:
            params.created_on = created_on
        if self.throttled_only:
            params.throttled_only = True

        aai.settings.api_key = api_key

        try:
            transcriber = aai.Transcriber()

            if limit == 0:
                params.limit = _ALL_PAGES_BATCH_LIMIT
                page = transcriber.list_transcripts(params)
                transcripts = self._convert_page_to_data_list(page)
                seen_cursors: set[str] = set()

                while True:
                    page_details = getattr(page, "page_details", None)
                    before_id = (
                        getattr(page_details, "before_id_of_prev_url", None) if page_details is not None else None
                    )
                    if not before_id or before_id in seen_cursors:
                        break
                    seen_cursors.add(before_id)
                    params.before_id = before_id
                    page = transcriber.list_transcripts(params)
                    transcripts.extend(self._convert_page_to_data_list(page))
            else:
                page = transcriber.list_transcripts(params)
                transcripts = self._convert_page_to_data_list(page)

        except Exception as e:  # noqa: BLE001
            logger.debug("Error listing transcripts", exc_info=True)
            return self._error_result(f"An error occurred: {e}")

        self.status = transcripts
        return transcripts
