"""Check whether an answer states numbers or names its source does not contain."""

from __future__ import annotations

from typing import Any

from lfx.custom.custom_component.component import Component
from lfx.io import BoolInput, FloatInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data

from lfx_bundles.tensorust.tensorust_common import (
    DEFAULT_TIMEOUT_SECONDS,
    ROUTER_BASE_URL,
    ROUTER_DOCS_URL,
    TensorustAPIError,
    router_headers,
    secret_value,
    tensorust_request,
)


def unsupported_items(body: dict[str, Any]) -> list[str]:
    unsupported = body.get("unsupported") or {}
    return [str(m) for m in (*(unsupported.get("numbers") or []), *(unsupported.get("names") or []))]


def apply_verdict(body: dict[str, Any], *, strict: bool) -> dict[str, Any]:
    """Add the component's verdict and a one-line summary to the service answer.

    ``service_flagged`` is the service's own verdict (probability at or above its threshold,
    calibrated on long RAGTruth answers). In strict mode any unsupported number or name
    also flags the answer, which suits short answers where one wrong figure matters.
    """
    missing = unsupported_items(body)
    flagged = bool(body.get("flagged")) or (strict and bool(missing))
    text = (
        f"{'Flagged' if flagged else 'Not flagged'}: hallucination probability {body.get('hallucination_probability')}"
    )
    if body.get("threshold") is not None:
        text += f" (threshold {body['threshold']})"
    text += (
        ". Not in the source: " + ", ".join(missing) + "." if missing else ". Every number and name is in the source."
    )
    return {**body, "service_flagged": bool(body.get("flagged")), "flagged": flagged, "text": text}


class TensorustGroundingCheckComponent(Component):
    """Score an answer against the source it was given.

    Lists the numbers and names in the answer that the source (retrieved context, documents,
    tool output) does not contain, and scores the answer. The default check is lexical and
    makes no LLM call; on the 2,700 human-labelled RAGTruth test responses its score reaches
    AUC 0.802. Strict mode (the default) flags any unsupported number or name; otherwise only
    a score at or above the service threshold flags. With an API key, Model Check adds a
    model-based verification on top.

    Without a key the check runs as a rate-limited demo; with a key it is billed per check.
    """

    display_name = "Tensorust Grounding Check"
    description = "Flag answers that state numbers or names their source does not contain."
    documentation: str = ROUTER_DOCS_URL
    icon = "Tensorust"
    name = "TensorustGroundingCheck"

    inputs = [
        MessageTextInput(
            name="context",
            display_name="Source",
            info="The text the answer must be grounded in: retrieved context, documents or tool output.",
            required=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="response",
            display_name="Answer",
            info="The answer to check.",
            required=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="question",
            display_name="Question",
            info="Optional: the question the answer responds to.",
            tool_mode=True,
        ),
        SecretStrInput(
            name="api_key",
            display_name="Tensorust Router API Key",
            info="Optional trk_ key. Without one the check runs as a rate-limited demo.",
            value="TENSORUST_ROUTER_API_KEY",
            required=False,
        ),
        BoolInput(
            name="strict",
            display_name="Flag Any Unsupported Item",
            info="Flag the answer when any number or name in it is missing from the source. "
            "Off: flag only when the hallucination probability reaches the service threshold.",
            value=True,
            advanced=True,
        ),
        BoolInput(
            name="model_check",
            display_name="Model Check",
            info="With an API key, add a model-based verification to the lexical check.",
            value=False,
            advanced=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for the check.",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Result", name="result", method="check_grounding"),
    ]

    def check_grounding(self) -> Data:
        """Return the verdict: ``hallucination_probability``, ``flagged`` and the ``unsupported`` items."""
        source = str(self.context or "").strip()
        answer = str(self.response or "").strip()
        if not source or not answer:
            msg = "Both Source and Answer are required."
            self.status = msg
            return Data(data={"error": msg, "text": msg})
        api_key = secret_value(self.api_key)
        payload: dict[str, Any] = {"source": source, "answer": answer}
        if str(self.question or "").strip():
            payload["question"] = str(self.question).strip()
        if self.model_check and api_key:
            payload["verify"] = True
        try:
            body = tensorust_request(
                "POST",
                f"{ROUTER_BASE_URL}/v1/grounding",
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
                payload=payload,
                headers=router_headers(api_key),
            )
        except TensorustAPIError as exc:
            logger.error(str(exc))
            self.status = str(exc)
            return Data(data={"error": str(exc), "text": str(exc)})
        result = Data(data=apply_verdict(body, strict=bool(self.strict)))
        self.status = result
        return result
