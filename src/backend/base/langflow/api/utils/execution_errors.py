"""Client-facing error policy for owner and delegated workflow execution."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, TypeVar

from fastapi import HTTPException, status
from lfx.integrations.errors import IntegrationError
from lfx.services.model_provider_policy import ModelProviderPolicyError

_E = TypeVar("_E", bound=BaseException)

SAFE_WORKFLOW_ERROR_MESSAGE = "Workflow execution failed."
SAFE_TOOL_ERROR_MESSAGE = "Tool execution failed."

# Generic replacement for an integration error's own sentence on paths where the
# caller is not the connection's owner. The typed fields still cross (a client
# needs the code to render the right call to action); only free text is dropped.
SAFE_INTEGRATION_ERROR_MESSAGE = "This flow could not use one of its connections."

# The same for a model the deployment's model policy blocks: a delegated caller (a
# service account on a serving plane is never the flow's owner) gets the code and
# the provider to pass to an administrator, but not the model the owner chose.
SAFE_MODEL_POLICY_MESSAGE = "This flow uses a model that is not enabled here."
MODEL_POLICY_HINT = "Ask an administrator to enable the model."


@dataclass(frozen=True, slots=True)
class ExecutionErrorDetails:
    """The error fields that may cross an execution API boundary.

    ``code`` and the fields after it are populated only for
    ``lfx.integrations.errors.IntegrationError``; they stay ``None``/``False`` for
    every other failure, so existing consumers of ``message``/``stack_trace`` are
    unchanged.
    """

    message: str
    stack_trace: str
    code: str | None = None
    hint: str | None = None
    provider: str | None = None
    retryable: bool = False
    retry_after: float | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def as_client_body(self) -> dict[str, Any]:
        """The typed body an integration failure sends to a client.

        Only meaningful when ``code`` is set; callers gate on that.
        """
        body: dict[str, Any] = {"error_code": self.code, "message": self.message}
        if self.hint:
            body["hint"] = self.hint
        if self.provider:
            body["provider"] = self.provider
        body["retryable"] = self.retryable
        if self.retry_after is not None:
            body["retry_after"] = self.retry_after
        # Owner diagnostics only: ``_integration_details`` leaves ``details`` empty
        # for a delegated or public caller. The traceback is not repeated here; the
        # build stream sends it as ``stackTrace`` beside this body.
        if self.details:
            body["details"] = self.details
        return body


def _integration_details(
    error: IntegrationError, *, expose_details: bool, stack_trace: str | None = None
) -> ExecutionErrorDetails:
    """Build the typed body for an integration failure under either error policy.

    An ``IntegrationError`` is sanitized by construction (URLs and e-mail
    addresses are scrubbed when it is raised), so the code, hint, provider and
    retry metadata are safe on every path and are always emitted -- INT-8's UI
    turns the code into a "reconnect this integration" call to action, and a
    public visitor seeing a generic sentence with no code has nothing to act on.

    The error's own ``safe_message`` still names a non-secret handle
    (``Connection 'google/work' could not be resolved``), which tells a delegated
    or anonymous caller which account the owner uses. It is emitted only when the
    caller is entitled to owner diagnostics.
    """
    return ExecutionErrorDetails(
        message=error.safe_message if expose_details else SAFE_INTEGRATION_ERROR_MESSAGE,
        # A flow owner debugging their own run keeps the traceback every other
        # error class gives them; a delegated or public caller never does.
        stack_trace=(stack_trace or "") if expose_details else "",
        code=error.code,
        hint=error.hint,
        provider=error.provider,
        retryable=error.retryable,
        retry_after=getattr(error, "retry_after", None),
        details=dict(error.details) if expose_details else {},
    )


def _find_integration_error(error: BaseException) -> IntegrationError | None:
    """Find a typed failure through graph/vertex wrappers without undoing HTTP policy."""
    return _find_cause(error, IntegrationError)


def _find_cause(error: BaseException, kind: type[_E]) -> _E | None:
    """The first ``kind`` in the displayed exception chain, stopping at an HTTP translation."""
    current: BaseException | None = error
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, kind):
            return current
        # An HTTP error is an intentional status/body translation, including a
        # denial masked as 404. Its underlying cause must not replace that policy.
        if isinstance(current, HTTPException):
            return None
        # Follow Python's displayed chain: an explicit cause wins over context,
        # and ``raise ... from None`` deliberately hides the preceding failure.
        current = current.__cause__ or (None if current.__suppress_context__ else current.__context__)
    return None


def _delegated_model_policy_details(error: BaseException, *, expose_details: bool) -> ExecutionErrorDetails | None:
    """A model policy denial, typed for a caller who does not own the flow.

    The owner keeps the policy's own sentence, which names the model, through the
    ordinary owner path. Anyone else used to get only the generic workflow failure,
    so a service account could not tell an administrator what to enable. It now
    gets the stable ``policy-blocked`` code and the provider, the shape an
    integration policy denial already has.
    """
    if expose_details:
        return None
    policy_error = _find_cause(error, ModelProviderPolicyError)
    if policy_error is None:
        return None
    return ExecutionErrorDetails(
        message=SAFE_MODEL_POLICY_MESSAGE,
        stack_trace="",
        code="policy-blocked",
        hint=MODEL_POLICY_HINT,
        provider=policy_error.provider_id,
    )


def error_details_for_client(
    error: Exception,
    *,
    expose_details: bool,
    message: str | None = None,
    stack_trace: str | None = None,
) -> ExecutionErrorDetails:
    """Keep owner diagnostics while removing delegated/public runtime details."""
    if (integration_error := _find_integration_error(error)) is not None:
        return _integration_details(integration_error, expose_details=expose_details, stack_trace=stack_trace)
    if (policy := _delegated_model_policy_details(error, expose_details=expose_details)) is not None:
        return policy
    if expose_details:
        return ExecutionErrorDetails(
            message=message if message is not None else str(error),
            stack_trace=stack_trace or "",
        )
    return ExecutionErrorDetails(message=SAFE_WORKFLOW_ERROR_MESSAGE, stack_trace="")


def error_for_client(error: Exception, *, expose_details: bool) -> Exception:
    """Return an exception suitable for serializers that accept an exception object."""
    if (typed := integration_http_error(error, expose_details=expose_details)) is not None:
        return typed
    if expose_details:
        return error
    if isinstance(error, HTTPException):
        return HTTPException(
            status_code=error.status_code,
            detail=SAFE_WORKFLOW_ERROR_MESSAGE,
            headers=error.headers,
        )
    return RuntimeError(SAFE_WORKFLOW_ERROR_MESSAGE)


def error_for_message(error: Exception, *, expose_details: bool) -> Exception:
    """Return the exception an ``ErrorMessage`` should describe.

    ``error_for_client`` gives a typed failure an HTTP body, which a message would print as a dict.
    """
    details = error_details_for_client(error, expose_details=expose_details)
    if details.code is None:
        return error_for_client(error, expose_details=expose_details)
    # Some messages already end with their hint, and clients print both.
    hint = None if details.hint and details.hint in details.message else details.hint
    typed = IntegrationError(details.message, hint=hint, provider=details.provider)
    typed.code = details.code
    return typed


def integration_http_error(error: Exception, *, expose_details: bool) -> HTTPException | None:
    """The typed HTTPException for an integration failure, or ``None`` for anything else.

    Terminal run handlers wrap whatever a flow raised into a generic 500. That is
    right for a component that blew up, but wrong for a connection the caller is
    not allowed to use: the code, the status and the call to action all disappear.
    A model the policy blocks is typed the same way for a caller who does not own
    the flow (403 ``policy-blocked``); the owner keeps the untyped message.
    Call this first and raise the result when it is not ``None``.
    """
    integration_error = _find_integration_error(error)
    if integration_error is None:
        if (policy := _delegated_model_policy_details(error, expose_details=expose_details)) is not None:
            return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=policy.as_client_body())
        return None
    # Preserve the provider's status even when graph execution wrapped its error.
    details = _integration_details(integration_error, expose_details=expose_details)
    return HTTPException(status_code=integration_error.http_status or 400, detail=details.as_client_body())


def caller_owns_flow(flow: object, user: object) -> bool:
    """Return whether the request actor and stored flow owner are the same principal."""
    flow_user_id = getattr(flow, "user_id", None)
    user_id = getattr(user, "id", None)
    return flow_user_id is not None and user_id is not None and str(flow_user_id) == str(user_id)
