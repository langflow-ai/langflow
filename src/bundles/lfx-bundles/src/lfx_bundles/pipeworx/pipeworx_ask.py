"""Ask Pipeworx a plain-language question and return the sourced answer."""

from __future__ import annotations

import json

from lfx.custom.custom_component.component import Component
from lfx.io import FloatInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data

from lfx_bundles.pipeworx.pipeworx_common import (
    API_KEY_INFO,
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    PipeworxAPIError,
    pipeworx_request,
)


def _answer_text(answer: object) -> str:
    """Render the answer without the routing-metadata block that ``ask`` prepends."""
    items = answer if isinstance(answer, list) else [answer]
    payload = [item for item in items if not (isinstance(item, dict) and "ask_pipeworx" in item)]
    value = payload if payload else answer
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


class PipeworxAskComponent(Component):
    """Ask Pipeworx a question; it routes to the right live data source and runs it."""

    display_name = "Pipeworx Ask"
    description = (
        "Ask Pipeworx a plain-language question. It picks the right live public data source "
        "(SEC filings, FDA, economic data, weather and more) and returns the sourced answer. Works without a key."
    )
    documentation = DOCUMENTATION_URL
    icon = "Plug"
    name = "PipeworxAsk"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Pipeworx API Key",
            info=API_KEY_INFO,
            required=False,
        ),
        MessageTextInput(
            name="question",
            display_name="Question",
            info="The question to answer from live data, such as 'latest Apple 10-K revenue'.",
            required=True,
            tool_mode=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for Pipeworx to answer.",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Answer", name="answer", method="ask"),
    ]

    def ask(self) -> Data:
        """Return the answer as one ``Data``; the full response is in ``data``."""
        question = str(self.question or "").strip()
        if not question:
            error = "Enter a question."
            self.status = error
            return Data(text=error, data={"error": error})
        try:
            body = pipeworx_request(
                "POST",
                "/ask",
                api_key=self.api_key,
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
                json={"question": question},
            )
        except PipeworxAPIError as exc:
            logger.error(str(exc))
            self.status = str(exc)
            return Data(text=str(exc), data={"error": str(exc)})
        result = Data(text=_answer_text(body.get("answer")), data=body)
        self.status = result
        return result
