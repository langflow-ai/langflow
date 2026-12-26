"""Provider-agnostic, error-driven model-call remediation.

Some models reject a request that siblings accept — e.g. OpenAI ``gpt-5.6``
refuses function tools together with ``reasoning_effort`` on
``/v1/chat/completions`` and demands the Responses API. That constraint is not
exposed by any provider's model listing, so a static per-model table would
always lag new models. Instead we match the provider's ERROR TEXT to a
remediation (constructor-kwarg overrides), let the caller retry with those
overrides, and remember the winning overrides per model so later calls
pre-apply them (discover-once).

This module is the pure data layer: the registry, matching, the per-model cache,
and ``apply_overrides_to_model`` (attribute-level application, no provider SDK
import). The retry orchestration (rebuild + re-invoke) lives at the model-call
site and consumes ``find_remediation`` / ``cached_overrides`` / ``remember``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Remediation:
    """A recognized model constraint and the kwargs that work around it.

    ``markers`` are lowercase substrings; the error matches when ANY is present
    (they are alternate phrasings of the same constraint). ``providers`` empty
    means the remediation applies to any provider. Provider allowlists are
    strict: a missing provider does not satisfy a provider-scoped remediation.
    """

    name: str
    markers: tuple[str, ...]
    overrides: dict[str, Any]
    providers: tuple[str, ...] = field(default_factory=tuple)

    def matches(self, error_msg: str | None, provider: str | None) -> bool:
        if self.providers and provider not in self.providers:
            return False
        lowered = (error_msg or "").lower()
        return any(marker in lowered for marker in self.markers)


# The registry. Each entry keys on the provider's error text, never a model name,
# so new models that hit the same constraint are covered without a code change.
REMEDIATIONS: tuple[Remediation, ...] = (
    Remediation(
        name="openai-responses-api-for-tools",
        # gpt-5.6+ reasoning models reject tools + reasoning_effort on
        # chat/completions and point at the Responses API in the 400 body.
        markers=(
            "function tools with reasoning_effort are not supported",
            "use function tools, use /v1/responses",
            # Newer wording (GH-17247), which only suggests the Responses API.
            "function tools conflict with the default 'reasoning_effort' in chat completions",
        ),
        overrides={"use_responses_api": True},
        providers=("OpenAI",),
    ),
    Remediation(
        # Models that only accept the default temperature reject an explicitly set
        # one at call time: Claude 5 calls it "deprecated" (GH-14291), while OpenAI
        # and Azure reasoning models (o-series, gpt-5*) answer with "'temperature'
        # is not supported with this model" or "'temperature' does not support
        # <value> ... Only the default (1) value is supported". Dropping temperature
        # (→ provider default) is the fix for all of them. Markers stay narrow so a
        # genuine out-of-range value ("temperature must be between 0 and 2"), which
        # only the user can fix, still surfaces.
        name="temperature-unsupported",
        markers=(
            "`temperature` is deprecated",
            "temperature is deprecated",
            "'temperature' is not supported",
            "'temperature' does not support",
        ),
        overrides={"temperature": None},
    ),
    Remediation(
        name="top-k-unsupported",
        markers=("`top_k` is deprecated",),
        overrides={"top_k": None},
    ),
    Remediation(
        name="top-p-unsupported",
        markers=("`top_p` is deprecated",),
        overrides={"top_p": None},
    ),
)


def find_remediation(
    error_msg: str | None,
    provider: str | None,
    *,
    already_applied: set[str],
) -> Remediation | None:
    """Return the first matching remediation not yet applied this attempt."""
    for remediation in REMEDIATIONS:
        if remediation.name in already_applied:
            continue
        if remediation.matches(error_msg, provider):
            return remediation
    return None


# Runtime, process-scoped memory of overrides that worked, keyed per model so a
# constraint is discovered once and pre-applied thereafter.
_REMEDIATION_CACHE: dict[str, dict[str, Any]] = {}


def _model_key(provider: str | None, model_name: str | None) -> str:
    return f"{provider or ''}:{model_name or ''}"


def cached_overrides(provider: str | None, model_name: str | None) -> dict[str, Any]:
    """Return a copy of the overrides remembered for this model (empty if none)."""
    return dict(_REMEDIATION_CACHE.get(_model_key(provider, model_name), {}))


def remember(provider: str | None, model_name: str | None, overrides: dict[str, Any]) -> None:
    """Merge ``overrides`` into the remembered set for this model.

    The write is PROVISIONAL until the retry it enables actually succeeds: the cache is
    process-global, so a remembered override that did not fix anything would silently
    poison every later request for that model. Callers must snapshot with
    ``cached_overrides`` first and call ``restore_overrides`` if the retry still fails.
    """
    _REMEDIATION_CACHE.setdefault(_model_key(provider, model_name), {}).update(overrides)


def restore_overrides(provider: str | None, model_name: str | None, snapshot: dict[str, Any]) -> None:
    """Put this model's remembered set back to ``snapshot``, undoing a provisional ``remember``."""
    key = _model_key(provider, model_name)
    if snapshot:
        _REMEDIATION_CACHE[key] = dict(snapshot)
    else:
        _REMEDIATION_CACHE.pop(key, None)


def reset_remediation_cache() -> None:
    """Drop all remembered overrides (test isolation / manual reset)."""
    _REMEDIATION_CACHE.clear()


def apply_overrides_to_model(model: Any, overrides: dict[str, Any]) -> bool:
    """Apply ``overrides`` to an already-instantiated chat model, in place.

    Returns True only when every override landed, so a caller that cannot apply a
    fix re-raises the provider error instead of retrying an unchanged request.
    Unknown attributes are never created: silently attaching one would turn a
    clear provider error into a request that fails again for a hidden reason.
    Cleared fields are also removed from ``additional_model_request_fields``
    when that dictionary carries them, even if a matching attribute exists.

    Mutating in place (rather than rebuilding) is what lets the fix reach a model
    already wrapped in a prompt chain or ``with_config`` binding — those hold a
    reference to this same object, so the next invoke picks the change up.
    """
    if not overrides:
        return False
    for key, value in overrides.items():
        fields = getattr(model, "additional_model_request_fields", None)
        in_fields = value is None and isinstance(fields, dict) and key in fields
        has_attribute = hasattr(model, key)
        if not in_fields and not has_attribute:
            return False
        try:
            if in_fields:
                # Bedrock Converse carries top_k only in this dictionary. Replace
                # it so clearing a field leaves shared input dictionaries intact.
                model.additional_model_request_fields = {k: v for k, v in fields.items() if k != key}
            if has_attribute:
                setattr(model, key, value)
        except (AttributeError, TypeError, ValueError):
            return False
    return True
