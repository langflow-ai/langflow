"""Shared HTTP client and validation helpers for the Lusor bundle components.

Lusor exposes a REST API for controlling real iPhone and Android devices and
extracting mobile app data. Requests authenticate with the ``X-Api-Key`` header
against ``https://api.lusor.ai`` (or a validated HTTPS / loopback HTTP base URL)
with HTTP redirects disabled.
"""

from __future__ import annotations

import json
import math
import os
import re
import time
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import httpcore
import httpx

if TYPE_CHECKING:
    import ssl
    from collections.abc import Callable, Iterable

    from typing_extensions import Self

DEFAULT_BASE_URL = "https://api.lusor.ai"
DOCUMENTATION_URL = "https://docs.lusor.ai/api-reference/introduction"
API_KEY_INFO = (
    "Your Lusor API key sent in the X-Api-Key header. "
    "Provide it directly or select a Langflow LUSOR_API_KEY Global Variable."  # pragma: allowlist secret
)

DEFAULT_POLL_INTERVAL_SECONDS = 2.0
DEFAULT_TIMEOUT_SECONDS = 180.0
MAX_TIMEOUT_SECONDS = 900.0
_ERROR_DETAIL_LIMIT = 300
_MIN_DIRECT_ACTIONS = 1
_MAX_DIRECT_ACTIONS = 100
_HTTP_REDIRECT_MIN = 300
_HTTP_ERROR_MIN = 400

STANDARD_TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled"})
AGENT_TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled", "awaiting_human"})

_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "[::1]"})
_TASK_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_REF_RE = re.compile(r"^@?(?:s(?:0|[1-9][0-9]*):)?e(?:0|[1-9][0-9]*)$")
_CONTROL_OR_SPACE_RE = re.compile(r"[\s\x00-\x1f\x7f]")
_HEADER_SECRET_RE = re.compile(r"(x-api-key\s*[:=]\s*)([^\s\"',;]+)", re.IGNORECASE)
_BEARER_SECRET_RE = re.compile(r"(authorization\s*[:=]\s*bearer\s+)([^\s\"',;]+)", re.IGNORECASE)

_ALLOWED_DIRECT_TYPES = frozenset(
    {
        "tap",
        "fill",
        "swipe",
        "type",
        "key",
        "clear",
        "back",
        "home",
        "recent",
        "openApp",
        "stopApp",
        "openUrl",
        "setClipboard",
        "wait",
        "screenshot",
        "state",
    }
)


class LusorClientError(RuntimeError):
    """Error raised when a Lusor API call fails."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        error_code: str | None = None,
        task_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code
        self.task_id = task_id


class LusorTimeoutError(LusorClientError):
    """Error raised when polling a Lusor task exceeds its timeout."""


class _PollDeadlineState:
    """Mutable per-context deadline state shared between request setup and httpcore I/O."""

    __slots__ = ("clamped", "deadline")

    def __init__(self, deadline: float) -> None:
        self.deadline = deadline
        self.clamped = False


_POLL_DEADLINE_VAR: ContextVar[_PollDeadlineState | None] = ContextVar("lusor_poll_deadline", default=None)


def _clamp_deadline_timeout(
    timeout: float | None,
    monotonic_fn: Callable[[], float],
    timeout_exc: type[httpcore.TimeoutException],
) -> float | None:
    state = _POLL_DEADLINE_VAR.get()
    if state is None:
        return timeout
    remaining = state.deadline - monotonic_fn()
    if remaining <= 0:
        state.clamped = True
        msg = "Lusor API polling deadline exceeded."
        raise timeout_exc(msg)
    if timeout is None or remaining <= timeout:
        state.clamped = True
        return remaining
    state.clamped = False
    return timeout


class _DeadlineNetworkStream(httpcore.NetworkStream):
    """Wrap an httpcore NetworkStream to clamp every socket call to the active poll deadline."""

    def __init__(self, stream: httpcore.NetworkStream, monotonic_fn: Callable[[], float]) -> None:
        self._stream = stream
        self._monotonic = monotonic_fn

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        effective = _clamp_deadline_timeout(timeout, self._monotonic, httpcore.ReadTimeout)
        return self._stream.read(max_bytes, timeout=effective)

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        effective = _clamp_deadline_timeout(timeout, self._monotonic, httpcore.WriteTimeout)
        self._stream.write(buffer, timeout=effective)

    def close(self) -> None:
        self._stream.close()

    def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore.NetworkStream:
        effective = _clamp_deadline_timeout(timeout, self._monotonic, httpcore.ConnectTimeout)
        upgraded = self._stream.start_tls(
            ssl_context,
            server_hostname=server_hostname,
            timeout=effective,
        )
        return _DeadlineNetworkStream(upgraded, self._monotonic)

    def get_extra_info(self, info: str) -> Any:
        return self._stream.get_extra_info(info)


class _DeadlineSyncBackend(httpcore.NetworkBackend):
    """Wrap an httpcore NetworkBackend to enforce the active poll deadline across connects and streams."""

    def __init__(self, backend: httpcore.NetworkBackend, monotonic_fn: Callable[[], float]) -> None:
        self._backend = backend
        self._monotonic = monotonic_fn

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.NetworkStream:
        effective = _clamp_deadline_timeout(timeout, self._monotonic, httpcore.ConnectTimeout)
        stream = self._backend.connect_tcp(
            host,
            port,
            timeout=effective,
            local_address=local_address,
            socket_options=socket_options,
        )
        return _DeadlineNetworkStream(stream, self._monotonic)

    def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.NetworkStream:
        effective = _clamp_deadline_timeout(timeout, self._monotonic, httpcore.ConnectTimeout)
        stream = self._backend.connect_unix_socket(
            path,
            timeout=effective,
            socket_options=socket_options,
        )
        return _DeadlineNetworkStream(stream, self._monotonic)

    def sleep(self, seconds: float) -> None:
        effective = _clamp_deadline_timeout(seconds, self._monotonic, httpcore.ConnectTimeout)
        self._backend.sleep(seconds if effective is None else effective)


def _install_deadline_backend(client: httpx.Client, monotonic_fn: Callable[[], float]) -> None:
    """Attach the deadline-enforcing network backend to all default and proxy httpcore pools."""
    transports: list[httpx.BaseTransport | None] = [client._transport, *client._mounts.values()]  # noqa: SLF001
    for item in transports:
        pool = getattr(item, "_pool", None)
        if pool is not None and hasattr(pool, "_network_backend"):
            base_backend = pool._network_backend  # noqa: SLF001
            pool._network_backend = _DeadlineSyncBackend(base_backend, monotonic_fn=monotonic_fn)  # noqa: SLF001


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_finite_non_negative_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(float(value)) and float(value) >= 0.0


def secret_value(value: Any) -> str:
    """Unwrap a ``SecretStr``-like value into a stripped string (empty when unset)."""
    if hasattr(value, "get_secret_value"):
        value = value.get_secret_value()
    if value is None:
        return ""
    if not isinstance(value, str):
        msg = "Lusor API key must be a string."
        raise TypeError(msg)
    return value.strip()


def validate_base_url(base_url: str | None) -> str:
    """Validate that the Lusor API base URL uses HTTPS or strict loopback HTTP without credentials."""
    if base_url is None:
        return DEFAULT_BASE_URL
    if not isinstance(base_url, str):
        msg = "Lusor API base URL must be a string."
        raise TypeError(msg)
    raw = base_url.strip()
    if not raw:
        return DEFAULT_BASE_URL
    if _CONTROL_OR_SPACE_RE.search(raw):
        msg = "Lusor API base URL must not contain whitespace or control characters."
        raise ValueError(msg)
    if "?" in raw or "#" in raw:
        msg = "Lusor API base URL must not contain query strings or fragments."
        raise ValueError(msg)
    if "@" in raw:
        msg = "Lusor API base URL must not include embedded credentials or '@' delimiters."
        raise ValueError(msg)

    parsed = urlsplit(raw)
    scheme = parsed.scheme.lower()
    if scheme not in ("https", "http"):
        msg = "Lusor API base URL must use https://, or http:// strictly on loopback."
        raise ValueError(msg)
    if not parsed.hostname:
        msg = "Lusor API base URL must include a hostname."
        raise ValueError(msg)
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        msg = "Lusor API base URL must not include embedded credentials."
        raise ValueError(msg)
    if parsed.query or parsed.fragment:
        msg = "Lusor API base URL must not contain query strings or fragments."
        raise ValueError(msg)
    if scheme == "http" and parsed.hostname.lower() not in _LOOPBACK_HOSTS:
        msg = "Plain HTTP is only allowed strictly on loopback hosts (localhost, 127.0.0.1, ::1, [::1])."
        raise ValueError(msg)
    return raw.rstrip("/")


def validate_api_key(api_key: Any) -> str:
    """Validate an explicit Lusor API key without echoing its value."""
    if api_key is None:
        msg = "Lusor API key is required. Provide api_key directly or via a Langflow LUSOR_API_KEY Global Variable."
        raise ValueError(msg)
    trimmed = secret_value(api_key)
    if not trimmed or _CONTROL_OR_SPACE_RE.search(trimmed):
        msg = "Lusor API key must be a non-empty token with no whitespace or control characters."
        raise ValueError(msg)
    return trimmed


def resolve_base_url(base_url: str | None) -> str:
    """Resolve and validate the base URL from the provided value or ``LUSOR_API_BASE_URL``."""
    value = base_url if base_url is not None and str(base_url).strip() != "" else os.environ.get("LUSOR_API_BASE_URL")
    return validate_base_url(value)


def validate_task_id(task_id: Any) -> str:
    """Validate a task ID path segment before interpolating into a request path."""
    if not isinstance(task_id, str):
        msg = "task_id must be a non-empty string."
        raise TypeError(msg)
    trimmed = task_id.strip()
    if not trimmed or trimmed in (".", "..") or not _TASK_ID_RE.match(trimmed):
        msg = "task_id contains invalid characters."
        raise ValueError(msg)
    return trimmed


def validate_positive_seconds(name: str, value: Any, *, maximum: float | None = None) -> float:
    """Validate a positive duration in seconds and optionally cap it at ``maximum``."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        msg = f"{name} must be a positive number of seconds."
        raise TypeError(msg)
    seconds = float(value)
    if not math.isfinite(seconds) or seconds <= 0:
        msg = f"{name} must be a positive number of seconds."
        raise ValueError(msg)
    if maximum is not None and seconds > maximum:
        return maximum
    return seconds


def _validate_poll_options(
    poll_interval_seconds: float,
    timeout_seconds: float,
) -> tuple[float, float]:
    interval = validate_positive_seconds("poll_interval_seconds", poll_interval_seconds)
    timeout = validate_positive_seconds("timeout_seconds", timeout_seconds, maximum=MAX_TIMEOUT_SECONDS)
    return interval, timeout


def redact_secret(text: str, secret: str) -> str:
    """Redact the API key and credential headers from error text."""
    output = text
    trimmed = secret.strip()
    if trimmed:
        output = output.replace(trimmed, "[REDACTED]")
    if secret and secret != trimmed:
        output = output.replace(secret, "[REDACTED]")
    output = _HEADER_SECRET_RE.sub(r"\1[REDACTED]", output)
    return _BEARER_SECRET_RE.sub(r"\1[REDACTED]", output)


def parse_optional_json(raw: Any, field_name: str) -> Any:
    """Parse an optional JSON string input, returning ``None`` when blank."""
    if raw is None:
        return None
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return None
        try:
            return json.loads(stripped)
        except json.JSONDecodeError as exc:
            msg = f"{field_name} must be valid JSON."
            raise ValueError(msg) from exc
    return raw


def _validate_non_negative_int(field_name: str, value: Any) -> None:
    if not _is_int(value) or value < 0:
        msg = f"{field_name} must be a non-negative 0-based integer."
        raise ValueError(msg)


def _validate_tap_action(action: dict[str, Any]) -> None:
    has_ref = isinstance(action.get("ref"), str) and bool(action["ref"].strip())
    has_selector = any(
        isinstance(action.get(key), str) and bool(action[key].strip()) for key in ("text", "desc", "res")
    )
    has_coords = _is_finite_non_negative_number(action.get("x")) and _is_finite_non_negative_number(action.get("y"))
    if "index" in action:
        if not has_selector:
            msg = (
                "Legacy 1-based bare index tap targeting is unsupported. "
                "Use generational ref ('e0'), 0-based declarative selector ({text|desc|res, index}), or {x, y}."
            )
            raise ValueError(msg)
        _validate_non_negative_int("index", action["index"])
    if "ref" in action and (not isinstance(action["ref"], str) or not _REF_RE.match(action["ref"].strip())):
        msg = "Tap ref must match generational snapshot ref format such as 'e0' or 's1:e0'."
        raise ValueError(msg)
    if "seq" in action:
        _validate_non_negative_int("seq", action["seq"])
    if not has_ref and not has_selector and not has_coords:
        msg = "Tap action requires a snapshot ref ('e0'), a selector (text, desc, or res), or coordinates (x, y)."
        raise ValueError(msg)


def _validate_fill_action(action: dict[str, Any]) -> None:
    if "index" in action:
        if "selector" in action and action["selector"] is not None:
            msg = (
                "Top-level fill.index is unsupported when selector is present; "
                "put 0-based index inside selector ({text|desc|res, index})."
            )
            raise ValueError(msg)
        msg = (
            "Legacy 1-based bare index fill targeting is unsupported. "
            "Use generational ref ('e0') or selector ({text|desc|res, index})."
        )
        raise ValueError(msg)
    has_ref = "ref" in action
    has_selector = "selector" in action and action["selector"] is not None
    if has_ref and (not isinstance(action["ref"], str) or not _REF_RE.match(action["ref"].strip())):
        msg = "Fill ref must match generational snapshot ref format such as 'e0' or 's1:e0'."
        raise ValueError(msg)
    if "seq" in action:
        _validate_non_negative_int("seq", action["seq"])
    if has_selector:
        selector = action["selector"]
        if not isinstance(selector, dict):
            msg = "Fill selector must be a dict."
            raise ValueError(msg)
        matched_keys = [
            key for key in ("text", "desc", "res") if isinstance(selector.get(key), str) and bool(selector[key].strip())
        ]
        if len(matched_keys) != 1:
            msg = "Fill selector requires exactly one of 'text', 'desc', or 'res'."
            raise ValueError(msg)
        if "index" in selector:
            _validate_non_negative_int("selector.index", selector["index"])
    if not has_ref and not has_selector:
        msg = "Fill action requires a snapshot ref ('e0') or a declarative selector."
        raise ValueError(msg)
    if not isinstance(action.get("text"), str) or not action["text"]:
        msg = "Fill action requires non-empty text."
        raise ValueError(msg)


def _validate_single_direct_action(action: Any) -> dict[str, Any]:
    if not isinstance(action, dict):
        msg = "Each direct action must be a dict."
        raise TypeError(msg)
    action_type = action.get("type")
    if not isinstance(action_type, str) or action_type not in _ALLOWED_DIRECT_TYPES:
        msg = f"Unsupported direct action type {action_type!r}."
        raise ValueError(msg)
    if action_type == "tap":
        _validate_tap_action(action)
    elif action_type == "fill":
        _validate_fill_action(action)
    return action


def validate_direct_actions(direct: Any) -> dict[str, Any] | list[dict[str, Any]]:
    """Validate direct interact action(s) against 0-based InteractEngine targeting rules."""
    if isinstance(direct, dict):
        return _validate_single_direct_action(direct)
    if isinstance(direct, list):
        if not _MIN_DIRECT_ACTIONS <= len(direct) <= _MAX_DIRECT_ACTIONS:
            msg = "direct action list must contain between 1 and 100 actions."
            raise ValueError(msg)
        return [_validate_single_direct_action(item) for item in direct]
    msg = "direct must be an action dict or a list of 1 to 100 action dicts."
    raise ValueError(msg)


def error_payload(exc: Exception) -> dict[str, Any]:
    """Return a dict carrying ``error``, ``text``, and any accepted ``task_id`` for a ``Data`` error output."""
    message = str(exc)
    payload: dict[str, Any] = {"error": message, "text": message}
    if isinstance(exc, LusorClientError):
        if exc.task_id:
            payload["task_id"] = exc.task_id
            payload["id"] = exc.task_id
        if exc.error_code:
            payload["error_code"] = exc.error_code
        if exc.status_code is not None:
            payload["status_code"] = exc.status_code
    return payload


def result_payload(result: dict[str, Any], *, text: str | None = None) -> dict[str, Any]:
    """Return a shallow copy of a Lusor API response dict, attaching ``text`` when extracted."""
    payload = dict(result)
    if text and "text" not in payload:
        payload["text"] = text
    return payload


class LusorRestClient:
    """HTTP client for the Lusor /v1 REST API with X-Api-Key auth and disabled redirects."""

    def __init__(
        self,
        api_key: Any = None,
        *,
        base_url: str | None = None,
        request_timeout: float = 30.0,
        transport: httpx.BaseTransport | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        monotonic_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self._api_key = validate_api_key(api_key)
        self.base_url = resolve_base_url(base_url)
        self._request_timeout = validate_positive_seconds("request_timeout", request_timeout)
        self._sleep = sleep_fn
        self._monotonic = monotonic_fn
        # INVARIANT: Redirects stay disabled so X-Api-Key is never forwarded across origins.
        self._http = httpx.Client(
            base_url=self.base_url,
            follow_redirects=False,
            timeout=self._request_timeout,
            transport=transport,
            headers={
                "X-Api-Key": self._api_key,
                "Accept": "application/json",
                "User-Agent": "lfx-bundles-lusor/1.0",
            },
        )
        if transport is None:
            _install_deadline_backend(self._http, self._monotonic)

    def __repr__(self) -> str:
        return f"LusorRestClient(base_url={self.base_url!r})"

    def __str__(self) -> str:
        return self.__repr__()

    def __getstate__(self) -> dict[str, Any]:
        msg = "LusorRestClient cannot be pickled."
        raise TypeError(msg)

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def _redact(self, text: str) -> str:
        return redact_secret(text, self._api_key)

    def _read_response_with_deadline(
        self,
        method: str,
        path: str,
        request_kwargs: dict[str, Any],
        deadline: float,
    ) -> tuple[int, bytes, str]:
        remaining = deadline - self._monotonic()
        if remaining <= 0:
            msg = "Lusor API request exceeded polling deadline."
            raise LusorClientError(msg, error_code="deadline_exceeded")
        configured_timeout = request_kwargs.get("timeout", self._request_timeout)
        request_kwargs["timeout"] = min(float(configured_timeout), remaining)
        state = _PollDeadlineState(deadline)
        token = _POLL_DEADLINE_VAR.set(state)
        try:
            with self._http.stream(method, path, **request_kwargs) as response:
                if deadline - self._monotonic() <= 0:
                    msg = "Lusor API request exceeded polling deadline."
                    raise LusorClientError(msg, error_code="deadline_exceeded")
                status_code = response.status_code
                encoding = response.encoding or "utf-8"
                if _HTTP_REDIRECT_MIN <= status_code < _HTTP_ERROR_MIN:
                    return status_code, b"", encoding
                chunks: list[bytes] = []
                for chunk in response.iter_bytes():
                    if deadline - self._monotonic() <= 0:
                        msg = "Lusor API request exceeded polling deadline."
                        raise LusorClientError(msg, error_code="deadline_exceeded")
                    chunks.append(chunk)
                if deadline - self._monotonic() <= 0:
                    msg = "Lusor API request exceeded polling deadline."
                    raise LusorClientError(msg, error_code="deadline_exceeded")
                return status_code, b"".join(chunks), encoding
        except httpx.TimeoutException as exc:
            if state.clamped or deadline - self._monotonic() <= 0:
                msg = "Lusor API request exceeded polling deadline."
                raise LusorClientError(msg, error_code="deadline_exceeded") from None
            msg = f"Lusor API request failed: {self._redact(str(exc))}"
            raise LusorClientError(msg, error_code="request_timeout") from None
        except httpx.HTTPError as exc:
            msg = f"Lusor API request failed: {self._redact(str(exc))}"
            raise LusorClientError(msg) from None
        finally:
            _POLL_DEADLINE_VAR.reset(token)

    def request_json(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
        deadline: float | None = None,
    ) -> dict[str, Any]:
        if not path.startswith("/v1/"):
            msg = "API path must start with /v1/."
            raise ValueError(msg)
        filtered_params = {k: v for k, v in params.items() if v is not None and str(v) != ""} if params else None
        request_kwargs: dict[str, Any] = {"json": body, "params": filtered_params}
        if timeout is not None:
            request_kwargs["timeout"] = validate_positive_seconds("timeout", timeout)

        if deadline is not None:
            status_code, raw_bytes, encoding = self._read_response_with_deadline(
                method,
                path,
                request_kwargs,
                deadline,
            )
        else:
            try:
                response = self._http.request(method, path, **request_kwargs)
            except httpx.TimeoutException as exc:
                msg = f"Lusor API request failed: {self._redact(str(exc))}"
                raise LusorClientError(msg, error_code="request_timeout") from None
            except httpx.HTTPError as exc:
                msg = f"Lusor API request failed: {self._redact(str(exc))}"
                raise LusorClientError(msg) from None
            status_code = response.status_code
            raw_bytes = response.content
            encoding = response.encoding or "utf-8"

        if _HTTP_REDIRECT_MIN <= status_code < _HTTP_ERROR_MIN:
            msg = f"Lusor API returned redirect HTTP {status_code}; redirects are blocked to protect API keys."
            raise LusorClientError(
                msg,
                status_code=status_code,
                error_code="redirect_blocked",
            )

        payload: Any = None
        if raw_bytes:
            try:
                payload = json.loads(raw_bytes)
            except ValueError:
                payload = None

        if status_code >= _HTTP_ERROR_MIN:
            error_code: str | None = None
            detail = f"HTTP {status_code}"
            if isinstance(payload, dict):
                raw_err = payload.get("error")
                raw_msg = payload.get("message")
                if isinstance(raw_err, str) and raw_err:
                    error_code = self._redact(raw_err)
                if isinstance(raw_msg, str) and raw_msg:
                    detail = raw_msg
                elif error_code:
                    detail = error_code
            elif raw_bytes:
                detail = raw_bytes.decode(encoding, errors="replace").strip()
            # Redact before truncating so a secret split at the limit cannot leak.
            safe_detail = self._redact(detail)[:_ERROR_DETAIL_LIMIT]
            msg = f"Lusor API error ({status_code}): {safe_detail}"
            raise LusorClientError(
                msg,
                status_code=status_code,
                error_code=error_code,
            )

        if not isinstance(payload, dict):
            msg = f"Lusor API returned an unexpected non-object response for {method} {path}."
            raise LusorClientError(msg, status_code=status_code)
        return payload

    @staticmethod
    def _poll_timeout_error(task_id: str, timeout: float, last_status: str) -> LusorTimeoutError:
        msg = (
            f"Lusor task {task_id} did not finish within {timeout:g}s (last status: {last_status}). "
            "Recover with operation='status' and this task_id instead of starting a duplicate."
        )
        return LusorTimeoutError(msg, error_code="timeout", task_id=task_id)

    @staticmethod
    def _poll_failure_error(task_id: str, exc: LusorClientError) -> LusorClientError:
        base_message = str(exc)
        suffix = (
            f"(task_id: {task_id}; recover with operation='status' and this task_id instead of starting a duplicate)"
        )
        msg = base_message if suffix in base_message else f"{base_message} {suffix}"
        return LusorClientError(
            msg,
            status_code=exc.status_code,
            error_code=exc.error_code,
            task_id=task_id,
        )

    def poll_task(
        self,
        status_path: str,
        task_id: str,
        terminal_statuses: frozenset[str],
        *,
        poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        workspace_id: str | None = None,
    ) -> dict[str, Any]:
        safe_id = validate_task_id(task_id)
        interval, timeout = _validate_poll_options(poll_interval_seconds, timeout_seconds)
        deadline = self._monotonic() + timeout
        last_status = "processing"

        while True:
            remaining = deadline - self._monotonic()
            if remaining <= 0:
                raise self._poll_timeout_error(safe_id, timeout, last_status)
            request_timeout = min(self._request_timeout, remaining)
            clamped = remaining <= self._request_timeout
            try:
                result = self.request_json(
                    "GET",
                    f"{status_path}/{safe_id}",
                    params={"workspaceId": workspace_id},
                    timeout=request_timeout,
                    deadline=deadline,
                )
            except LusorClientError as exc:
                if exc.error_code == "deadline_exceeded" or (
                    exc.status_code is None
                    and exc.error_code == "request_timeout"
                    and (clamped or deadline - self._monotonic() <= 0)
                ):
                    raise self._poll_timeout_error(safe_id, timeout, last_status) from None
                raise self._poll_failure_error(safe_id, exc) from None
            remaining = deadline - self._monotonic()
            if remaining <= 0:
                raise self._poll_timeout_error(safe_id, timeout, last_status)
            status = result.get("status")
            if isinstance(status, str) and status:
                last_status = status
            if isinstance(status, str) and status in terminal_statuses:
                result.setdefault("id", safe_id)
                return result
            self._sleep(min(interval, remaining))

    def _start_and_maybe_poll(
        self,
        path: str,
        payload: dict[str, Any],
        terminal_statuses: frozenset[str],
        *,
        status_path: str | None = None,
        wait: bool = True,
        poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        workspace_id: str | None = None,
    ) -> dict[str, Any]:
        if wait:
            poll_interval_seconds, timeout_seconds = _validate_poll_options(poll_interval_seconds, timeout_seconds)
        started = self.request_json("POST", path, body=payload)
        task_id = started.get("id")
        if not isinstance(task_id, str) or not task_id or not wait:
            return started
        result = self.poll_task(
            status_path or path,
            task_id,
            terminal_statuses,
            poll_interval_seconds=poll_interval_seconds,
            timeout_seconds=timeout_seconds,
            workspace_id=workspace_id,
        )
        if "liveViewUrl" in started and "liveViewUrl" not in result:
            result["liveViewUrl"] = started["liveViewUrl"]
        return result

    def scrape(
        self,
        payload: dict[str, Any],
        *,
        wait: bool = True,
        poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        workspace_id: str | None = None,
    ) -> dict[str, Any]:
        return self._start_and_maybe_poll(
            "/v1/scrape",
            payload,
            STANDARD_TERMINAL_STATUSES,
            wait=wait,
            poll_interval_seconds=poll_interval_seconds,
            timeout_seconds=timeout_seconds,
            workspace_id=workspace_id,
        )

    def scrape_status(
        self,
        task_id: str,
        *,
        wait: bool = False,
        poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        workspace_id: str | None = None,
    ) -> dict[str, Any]:
        safe_id = validate_task_id(task_id)
        if wait:
            poll_interval_seconds, timeout_seconds = _validate_poll_options(poll_interval_seconds, timeout_seconds)
            return self.poll_task(
                "/v1/scrape",
                safe_id,
                STANDARD_TERMINAL_STATUSES,
                poll_interval_seconds=poll_interval_seconds,
                timeout_seconds=timeout_seconds,
                workspace_id=workspace_id,
            )
        result = self.request_json(
            "GET",
            f"/v1/scrape/{safe_id}",
            params={"workspaceId": workspace_id},
        )
        result.setdefault("id", safe_id)
        return result

    def search(
        self,
        payload: dict[str, Any],
        *,
        wait: bool = True,
        poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        workspace_id: str | None = None,
    ) -> dict[str, Any]:
        return self._start_and_maybe_poll(
            "/v1/search",
            payload,
            STANDARD_TERMINAL_STATUSES,
            wait=wait,
            poll_interval_seconds=poll_interval_seconds,
            timeout_seconds=timeout_seconds,
            workspace_id=workspace_id,
        )

    def search_status(
        self,
        task_id: str,
        *,
        wait: bool = False,
        poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        workspace_id: str | None = None,
    ) -> dict[str, Any]:
        safe_id = validate_task_id(task_id)
        if wait:
            poll_interval_seconds, timeout_seconds = _validate_poll_options(poll_interval_seconds, timeout_seconds)
            return self.poll_task(
                "/v1/search",
                safe_id,
                STANDARD_TERMINAL_STATUSES,
                poll_interval_seconds=poll_interval_seconds,
                timeout_seconds=timeout_seconds,
                workspace_id=workspace_id,
            )
        result = self.request_json(
            "GET",
            f"/v1/search/{safe_id}",
            params={"workspaceId": workspace_id},
        )
        result.setdefault("id", safe_id)
        return result

    def interact_start(
        self,
        payload: dict[str, Any],
        *,
        wait: bool = True,
        poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        workspace_id: str | None = None,
    ) -> dict[str, Any]:
        if "direct" in payload:
            payload = {**payload, "direct": validate_direct_actions(payload["direct"])}
        has_turn = any(key in payload for key in ("prompt", "code", "direct"))
        status_path = "/v1/interact" if has_turn else "/v1/scrape"
        return self._start_and_maybe_poll(
            "/v1/interact",
            payload,
            AGENT_TERMINAL_STATUSES,
            status_path=status_path,
            wait=wait,
            poll_interval_seconds=poll_interval_seconds,
            timeout_seconds=timeout_seconds,
            workspace_id=workspace_id,
        )

    def interact_continue(
        self,
        task_id: str,
        payload: dict[str, Any],
        *,
        wait: bool = True,
        poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        workspace_id: str | None = None,
    ) -> dict[str, Any]:
        safe_id = validate_task_id(task_id)
        if "direct" in payload:
            payload = {**payload, "direct": validate_direct_actions(payload["direct"])}
        if wait:
            poll_interval_seconds, timeout_seconds = _validate_poll_options(poll_interval_seconds, timeout_seconds)
        started = self.request_json("POST", f"/v1/interact/{safe_id}", body=payload)
        if not wait:
            return started
        return self.poll_task(
            "/v1/interact",
            safe_id,
            AGENT_TERMINAL_STATUSES,
            poll_interval_seconds=poll_interval_seconds,
            timeout_seconds=timeout_seconds,
            workspace_id=workspace_id,
        )

    def interact_status(self, task_id: str, workspace_id: str | None = None) -> dict[str, Any]:
        safe_id = validate_task_id(task_id)
        result = self.request_json(
            "GET",
            f"/v1/interact/{safe_id}",
            params={"workspaceId": workspace_id},
        )
        result.setdefault("id", safe_id)
        return result

    def interact_stop(self, task_id: str) -> dict[str, Any]:
        safe_id = validate_task_id(task_id)
        return self.request_json("POST", f"/v1/interact/{safe_id}/stop")

    def agent(
        self,
        payload: dict[str, Any],
        *,
        wait: bool = True,
        poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        workspace_id: str | None = None,
    ) -> dict[str, Any]:
        return self._start_and_maybe_poll(
            "/v1/agent",
            payload,
            AGENT_TERMINAL_STATUSES,
            wait=wait,
            poll_interval_seconds=poll_interval_seconds,
            timeout_seconds=timeout_seconds,
            workspace_id=workspace_id,
        )

    def agent_status(self, task_id: str, workspace_id: str | None = None) -> dict[str, Any]:
        safe_id = validate_task_id(task_id)
        result = self.request_json(
            "GET",
            f"/v1/agent/{safe_id}",
            params={"workspaceId": workspace_id},
        )
        result.setdefault("id", safe_id)
        return result

    def stop_session(self, task_id: str, workspace_id: str | None = None) -> dict[str, Any]:
        safe_id = validate_task_id(task_id)
        body = {"workspaceId": workspace_id} if workspace_id else None
        return self.request_json("POST", f"/v1/sessions/{safe_id}/stop", body=body)
