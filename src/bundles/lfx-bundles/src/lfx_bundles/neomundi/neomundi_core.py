"""The measuring part of the NeoMundi LangFlow component, with no LangFlow import.

The component hands this module what it observed of one model call -- the
prompt, the answer, the model name, the provider's token count read from the
model's own usage metadata, and the latency it timed around the call, in
seconds -- and gets back one outcome: either a submitted measurement
(`POST /v1/govern`) or a named reason why nothing was sent.

Standard library only (``urllib``): the same core NeoMundi qualifies against
its production API in https://github.com/neomundi-io/neomundi-integrations.

Rules kept from the other connectors of neomundi-integrations:

* A missing or non-positive token count is refused by name. A count is
  never estimated or reconstituted here.
* No latency, no measurement. Latency is never invented.
* Sampling is deterministic in the run identifier: the same run is always
  either measured or not, so a sampled trace can be replayed.
* Without a key, or with Submit off, nothing leaves the process: the
  outcome carries the payload that WOULD have been sent, and costs nothing.
* The key travels in the `X-API-Key` header only, and never reaches an
  error message.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import math
import random
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

DEFAULT_BASE_URL = "https://api.neomundi.io"
GOVERN_PATH = "/v1/govern"
CONTEXT_HEADER = "X-Measurement-Context"
TIMEOUT_S = 30

# Outcome statuses. The `not_submitted_*` names are the ones the n8n and
# LiteLLM connectors already use for the same situations.
SUBMITTED = "submitted"
PREPARED = "prepared_not_submitted"
SAMPLED_OUT = "not_submitted_sampled_out"
NO_TOKEN_COUNT = "not_submitted_no_token_count"  # noqa: S105 -- a status name
INVALID_TOKEN_COUNT = "not_submitted_invalid_token_count"  # noqa: S105 -- a status name
NO_LATENCY = "not_submitted_no_latency"
NOT_A_MODEL_CALL = "not_submitted_not_a_model_call"
TRANSPORT_ERROR = "not_submitted_transport_error"


@dataclass
class Call:
    """What the workflow supplies about one model call."""

    response: Any = None
    prompt: Any = None
    model_name: Any = None
    total_tokens: Any = None
    latency_seconds: Any = None
    run_id: Any = None


@dataclass
class Settings:
    api_key: str = ""
    base_url: str = DEFAULT_BASE_URL
    submit: bool = True
    sample_rate: float = 1.0
    # Added to the submitted metadata. Not exposed in LangFlow: used by the E2
    # probe to mark its observations as technical (role=devrel-verify).
    metadata: dict = field(default_factory=dict)


@dataclass
class Outcome:
    status: str
    submitted: bool = False
    reason: str = ""
    request_id: str | None = None
    decision: str | None = None
    decision_basis: str | None = None
    measurement_status: str | None = None
    stability_score: float | None = None
    measurement_context_id: str | None = None
    payload: dict | None = None
    extra: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        out = {
            "status": self.status,
            "submitted": self.submitted,
            "reason": self.reason,
            "request_id": self.request_id,
            "decision": self.decision,
            "decision_basis": self.decision_basis,
            "measurement_status": self.measurement_status,
            "stability_score": self.stability_score,
            "measurement_context_id": self.measurement_context_id,
        }
        if self.payload is not None:
            out["payload"] = self.payload
        return out


def _as_text(value: Any) -> str | None:
    if value is None:
        return None
    text = value if isinstance(value, str) else str(value)
    return text if text.strip() else None


def token_count(value: Any) -> tuple[int | None, str | None]:
    """A positive integer read as is, or the name of the refusal."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None, NO_TOKEN_COUNT
    if isinstance(value, bool):
        return None, INVALID_TOKEN_COUNT
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None, INVALID_TOKEN_COUNT
    if math.isnan(number) or number <= 0 or number != int(number):
        return None, INVALID_TOKEN_COUNT
    return int(number), None


def latency_ms(value: Any) -> float | None:
    """The component times the call in SECONDS; the API takes milliseconds."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str) and not value.strip():
        return None
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(seconds) or seconds < 0 or math.isinf(seconds):
        return None
    return round(seconds * 1000.0, 3)


def sampled_in(run_id: Any, rate: float) -> bool:
    """Deterministic in the run identifier: the same run always decides alike.

    Without a run identifier the draw is random: the rate still holds, but a
    given call cannot be replayed to the same decision.
    """
    if rate >= 1:
        return True
    if rate <= 0:
        return False
    key = _as_text(run_id)
    if key is None:
        # Nothing to hash: honour the rate with a random draw (not reproducible),
        # rather than measure -- and bill -- every call.
        return random.random() < rate  # noqa: S311 -- sampling, not security
    bucket = int.from_bytes(hashlib.sha256(key.encode("utf-8")).digest()[:8], "big")
    return bucket / 2**64 < rate


def build_body(call: Call, tokens: int, latency: float, extra: dict | None = None) -> dict:
    prompt = _as_text(call.prompt)
    response = _as_text(call.response) or ""
    model = _as_text(call.model_name)
    raw = {
        "token_count": tokens,
        "latency_ms": latency,
        "response_length": len(response),
    }
    if prompt is not None:
        raw["prompt_length"] = len(prompt)
    if model is not None:
        raw["model_name"] = model
    body: dict = {"source_type": "llm", "mode": "OBS", "raw_metrics": raw, "llm_response": response}
    if prompt is not None:
        body["llm_prompt"] = prompt
    body["metadata"] = {**(extra or {}), "integration": "langflow-neomundi"}
    return body


def decide(call: Call, settings: Settings) -> tuple[Outcome | None, dict | None]:
    """Either a final outcome (a refusal) or the body to submit."""
    if _as_text(call.response) is None:
        return Outcome(NOT_A_MODEL_CALL, reason="No model answer was supplied: there is nothing to measure."), None
    tokens, refusal = token_count(call.total_tokens)
    if refusal is not None or tokens is None:
        return Outcome(
            refusal or NO_TOKEN_COUNT,
            reason=(
                "The connected model returned no token usage. Use a provider that reports it; "
                "a count is never estimated here."
                if refusal == NO_TOKEN_COUNT
                else "The token count is not a positive integer; it is refused rather than corrected."
            ),
        ), None
    latency = latency_ms(call.latency_seconds)
    if latency is None:
        return Outcome(
            NO_LATENCY,
            reason=("No latency was observed for this call; a latency is never invented here."),
        ), None
    body = build_body(call, tokens, latency, settings.metadata)
    if not sampled_in(call.run_id, settings.sample_rate):
        return Outcome(SAMPLED_OUT, reason=f"Not in the {settings.sample_rate:.0%} sample for this run."), None
    if not settings.api_key or not settings.submit:
        why = "Submit is off" if settings.api_key else "No NeoMundi API key is configured"
        return Outcome(
            PREPARED,
            reason=f"{why}: nothing left this process and nothing was billed.",
            payload=body,
        ), None
    return None, body


Opener = Callable[[urllib.request.Request, float], Any]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse every redirect: the key must never follow one to another host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ARG002
        return None


def _default_opener(request: urllib.request.Request, timeout: float) -> Any:
    return urllib.request.build_opener(_NoRedirect).open(request, timeout=timeout)


def submit(body: dict, settings: Settings, opener: Opener | None = None) -> Outcome:
    opener = opener or _default_opener
    base = (settings.base_url or DEFAULT_BASE_URL).rstrip("/")
    request = urllib.request.Request(  # noqa: S310 -- https base, fixed by default
        base + GOVERN_PATH,
        data=json.dumps(body).encode("utf-8"),
        method="POST",
        headers={
            "X-API-Key": settings.api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "langflow-neomundi",
        },
    )
    try:
        with opener(request, TIMEOUT_S) as res:
            text = res.read().decode("utf-8", errors="replace")
            context = res.headers.get(CONTEXT_HEADER) if getattr(res, "headers", None) else None
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:300] if exc.fp else ""
        except (OSError, http.client.HTTPException):
            detail = ""
        return Outcome(
            TRANSPORT_ERROR,
            reason=_scrub(f"The NeoMundi API answered HTTP {exc.code}: {detail}", settings),
        )
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
        return Outcome(
            TRANSPORT_ERROR,
            reason=_scrub(f"The NeoMundi API could not be reached: {exc}", settings),
        )
    try:
        data = json.loads(text)
    except ValueError:
        return Outcome(TRANSPORT_ERROR, reason="The NeoMundi API returned a body that is not JSON.")
    if not isinstance(data, dict):
        return Outcome(TRANSPORT_ERROR, reason="The NeoMundi API returned an unexpected body.")
    governance = data.get("governance") if isinstance(data.get("governance"), dict) else {}
    measurement = data.get("measurement") if isinstance(data.get("measurement"), dict) else {}
    quality = data.get("quality") if isinstance(data.get("quality"), dict) else {}
    score = quality.get("stability_score")
    return Outcome(
        SUBMITTED,
        submitted=True,
        reason="Measured: one billed observation.",
        request_id=data.get("request_id") if isinstance(data.get("request_id"), str) else None,
        decision=governance.get("decision") if isinstance(governance.get("decision"), str) else None,
        decision_basis=governance.get("decision_basis") if isinstance(governance.get("decision_basis"), str) else None,
        measurement_status=measurement.get("status") if isinstance(measurement.get("status"), str) else None,
        stability_score=float(score) if isinstance(score, (int, float)) and not isinstance(score, bool) else None,
        measurement_context_id=context,
    )


def _scrub(message: str, settings: Settings) -> str:
    return message.replace(settings.api_key, "***") if settings.api_key else message


def measure(call: Call, settings: Settings, opener: Opener | None = None) -> Outcome:
    outcome, body = decide(call, settings)
    if outcome is not None:
        return outcome
    if body is None:  # decide() returns one or the other
        return Outcome(TRANSPORT_ERROR, reason="Nothing was prepared to submit.")
    return submit(body, settings, opener)


def summary(outcome: Outcome) -> str:
    if outcome.submitted:
        parts = [f"NeoMundi measured this call: request_id {outcome.request_id}"]
        if outcome.decision:
            parts.append(f"decision {outcome.decision}")
        if outcome.stability_score is not None:
            parts.append(f"stability {outcome.stability_score}")
        return ", ".join(parts) + "."
    return f"NeoMundi did not submit ({outcome.status}). {outcome.reason}"
