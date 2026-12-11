"""NeoMundi Measured Model Call: a LangFlow component.

Placed where a flow would call its model, it:

1. invokes the connected ``LanguageModel`` once, with the input (and the
   optional system message), and times that call itself -- LangFlow does not
   put a latency on the messages a flow can read;
2. reads the token count the PROVIDER reported, through LangFlow's own
   ``extract_usage_from_message`` -- a count is never estimated;
3. hands both to the measuring core, which submits one observation to
   ``POST /v1/govern`` or names why it did not.

It returns the model's answer unchanged (``Model Response``) and the
measurement (``Measurement``). A measurement failure never breaks the flow: it
comes back as a named status. A model failure is the model's, and is raised.
Without a key, nothing leaves the process and nothing is billed.
"""

from __future__ import annotations

import time
from typing import Any

from lfx.custom.custom_component.component import Component
from lfx.io import (
    BoolInput,
    FloatInput,
    HandleInput,
    MessageTextInput,
    MultilineInput,
    Output,
    SecretStrInput,
)
from lfx.schema.data import Data
from lfx.schema.message import Message
from lfx.schema.token_usage import extract_usage_from_message

from lfx_bundles.neomundi import neomundi_core as core

DOCUMENTATION_URL = "https://docs.langflow.org/bundles-neomundi"
API_KEY_INFO = (
    "Optional. Without a key the component runs in free local mode: it calls the model, "
    "returns the payload that WOULD be sent, and sends nothing. "
    "Keys: https://neomundi.io/contact-us/"  # pragma: allowlist secret
)


def _model_name(llm: Any, message: Any) -> str | None:
    metadata = getattr(message, "response_metadata", None) or {}
    for key in ("model_name", "model"):
        value = metadata.get(key) if isinstance(metadata, dict) else None
        if value:
            return str(value)
    for attr in ("model_name", "model"):
        value = getattr(llm, attr, None)
        if isinstance(value, str) and value:
            return value
    return None


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [p.get("text", "") if isinstance(p, dict) else str(p) for p in content]
        return "".join(parts)
    return "" if content is None else str(content)


class NeoMundiMeasuredModelComponent(Component):
    """Call the connected model once, and measure that call with NeoMundi."""

    display_name = "NeoMundi Measured Model Call"
    description = (
        "Calls the connected model and measures the call with NeoMundi: a signed behavioural "
        "measurement (decision, stability score, request_id) the flow can branch on. "
        "Works without a key, in free local mode."
    )
    documentation = DOCUMENTATION_URL
    icon = "Gauge"
    name = "NeoMundiMeasuredModel"

    # Added to the submitted metadata; empty in LangFlow. The E2 probe sets it
    # to mark its observations as technical.
    extra_metadata: dict = {}

    inputs = [
        HandleInput(
            name="llm",
            display_name="Language Model",
            input_types=["LanguageModel"],
            required=True,
            info="The model to call and measure.",
        ),
        MessageTextInput(
            name="input_value",
            display_name="Input",
            required=True,
            tool_mode=True,
            info="The prompt sent to the model.",
        ),
        MultilineInput(
            name="system_message",
            display_name="System Message",
            advanced=True,
            info="Optional system instruction sent with the prompt.",
        ),
        SecretStrInput(
            name="neomundi_api_key",
            display_name="NeoMundi API Key",
            required=False,
            info=API_KEY_INFO,
        ),
        BoolInput(
            name="send_measurement",
            display_name="Send Measurement",
            value=True,
            advanced=True,
            info="Off: compute the payload locally and send nothing (nothing is billed).",
        ),
        FloatInput(
            name="sample_rate",
            display_name="Sample Rate",
            value=1.0,
            advanced=True,
            info="Share of runs measured, from 0 to 1. Deterministic in the Run Id.",
        ),
        MessageTextInput(
            name="run_id",
            display_name="Run Id",
            advanced=True,
            info="Identifier used for sampling. Same id, same decision.",
        ),
    ]

    outputs = [
        Output(display_name="Model Response", name="response", method="model_response"),
        Output(display_name="Measurement", name="measurement", method="measurement_data"),
    ]

    def _pre_run_setup(self):
        # One model call per build, shared by both outputs; a new build calls again.
        self._neomundi_result = None

    def _measure_once(self) -> tuple[str, dict]:
        cached = getattr(self, "_neomundi_result", None)
        if cached is not None:
            return cached
        from langchain_core.messages import HumanMessage, SystemMessage

        prompt = str(self.input_value or "")
        messages: list = []
        if str(self.system_message or "").strip():
            messages.append(SystemMessage(content=str(self.system_message)))
        messages.append(HumanMessage(content=prompt))

        started = time.perf_counter()
        answer = self.llm.invoke(messages)
        latency_s = time.perf_counter() - started

        usage = extract_usage_from_message(answer)
        text = _text(getattr(answer, "content", answer))
        call = core.Call(
            response=text,
            prompt=prompt,
            model_name=_model_name(self.llm, answer),
            total_tokens=usage.total_tokens if usage is not None else None,
            latency_seconds=latency_s,
            run_id=self.run_id or None,
        )
        rate = self.sample_rate
        settings = core.Settings(
            api_key=str(self.neomundi_api_key or "").strip(),
            submit=self.send_measurement is not False,
            sample_rate=1.0 if rate is None else float(rate),
            metadata=dict(self.extra_metadata),
        )
        outcome = core.measure(call, settings)
        result = outcome.as_dict()
        result["latency_ms"] = core.latency_ms(latency_s)
        result["token_count"] = call.total_tokens
        result["summary"] = core.summary(outcome)
        self._neomundi_result = (text, result)
        self.status = result["summary"]
        return self._neomundi_result

    def model_response(self) -> Message:
        text, _ = self._measure_once()
        # model_validate: ty cannot see `text` as a constructor field of Message.
        return Message.model_validate({"text": text})

    def measurement_data(self) -> Data:
        _, result = self._measure_once()
        return Data(data=result)
