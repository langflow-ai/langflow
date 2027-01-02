"""Shared HTTP plumbing for the Bright Data components.

Search and page requests go to ``https://ub.api.brightdata.com`` and every other
authenticated call to ``https://api.brightdata.com``. Both get the API key as a
Bearer token, and redirects are never followed. The only other request is the
public scraper catalog on ``docs.brightdata.com``, which is sent without the key.
"""

from __future__ import annotations

import time
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import httpx

if TYPE_CHECKING:
    from collections.abc import Generator

API_BASE_URL = "https://api.brightdata.com"
# SERP API and Web Unlocker requests have their own host.
REQUEST_BASE_URL = "https://ub.api.brightdata.com"
DOCUMENTATION_URL = "https://docs.brightdata.com"
API_KEYS_URL = (
    "https://brightdata.com/cp/setting/users"
    "?utm_source=alg&utm_medium=referral&utm_campaign=oss-repos&utm_content=langflow"
)
API_KEY_INFO = f"Your Bright Data API key. Create one at {API_KEYS_URL}"
COUNTRY_INFO = "Optional. The two-letter country to send the request from, such as us or de."

DEFAULT_SERP_ZONE = "langflow_serp"
DEFAULT_UNLOCKER_ZONE = "langflow_unlocker"
ZONE_INFO = (
    "Optional. The Bright Data zone to use. When empty, the component uses its own zone, "
    "{zone}, and creates it on first use, which needs an API key with admin permissions."
)

_USER_AGENT = "langflow-brightdata"
_NEW_ZONE_RETRY_DELAYS_SECONDS = (1.0, 3.0)
_COUNTRY_CODE_LENGTH = 2
# Upper bound on the response text echoed into an error message.
_ERROR_DETAIL_LIMIT = 300
_STATUS_LABELS = {
    401: "Bright Data rejected the API key (401)",
    402: "The Bright Data account has no balance or free requests left (402)",
    429: "Bright Data rate limit exceeded (429)",
}


class BrightDataAPIError(Exception):
    """A Bright Data request failed; the message is safe to show in the component output."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code

    @property
    def is_account_error(self) -> bool:
        """Whether the key, balance or permissions caused the failure, so another attempt cannot help."""
        return self.status_code in {401, 402, 403}

    @property
    def is_temporary(self) -> bool:
        """Whether the same request may succeed later."""
        return self.status_code is None or self.status_code == 429 or self.status_code >= 500  # noqa: PLR2004


def secret_value(value: Any) -> str:
    """Unwrap a ``SecretStr``-like value into a stripped plain string (empty when unset)."""
    if hasattr(value, "get_secret_value"):
        value = value.get_secret_value()
    return str(value or "").strip()


def text_value(value: Any) -> str:
    """Return a stripped string, or an empty one for anything that is not a string."""
    return value.strip() if isinstance(value, str) else ""


def require_http_url(value: Any) -> str:
    """Return the stripped URL, or raise when it is not an absolute http(s) URL."""
    url = str(value or "").strip()
    try:
        parsed = urlsplit(url)
        valid = parsed.scheme in {"http", "https"} and bool(parsed.hostname)
    except ValueError:  # e.g. an unmatched bracket in the host
        valid = False
    if not valid:
        msg = f"Enter an absolute http(s) URL, such as https://example.com; got {url!r}."
        raise BrightDataAPIError(msg, 400)
    return url


def country_code(value: Any) -> str:
    """Return a lowercase two-letter country code, or an empty string when unset."""
    code = str(value or "").strip().lower()
    if code and not (len(code) == _COUNTRY_CODE_LENGTH and code.isascii() and code.isalpha()):
        msg = f"Country must be a two-letter code, such as us or de; got {code!r}."
        raise BrightDataAPIError(msg, 400)
    return code


def _redact(text: str, api_key: str) -> str:
    """Replace the API key in text with ***."""
    return text.replace(api_key, "***") if api_key else text


def _error_message(response: httpx.Response, api_key: str) -> str:
    """Build a short, key-free error message from a failed API response."""
    # Redact before truncating, so a key cut at the limit cannot leak in part.
    detail = _redact(response.text.strip(), api_key)[:_ERROR_DETAIL_LIMIT]
    label = _STATUS_LABELS.get(response.status_code, f"Bright Data API error ({response.status_code})")
    return f"{label}: {detail}" if detail else label


def _auth_headers(key: str) -> dict[str, str]:
    """Return the request headers, or raise when the key is missing or malformed."""
    if not key:
        msg = f"Enter a Bright Data API key. Create one at {API_KEYS_URL}"
        raise BrightDataAPIError(msg, 401)
    # httpx echoes a header value it cannot encode, which would put the key in the error text.
    if not key.isascii() or not key.isprintable() or " " in key:
        msg = "The Bright Data API key contains characters that are not allowed. Copy it again."
        raise BrightDataAPIError(msg, 401)
    return {"Authorization": f"Bearer {key}", "User-Agent": _USER_AGENT}


@contextmanager
def _transport_errors(key: str, timeout: float) -> Generator[None, None, None]:
    """Raise httpx transport errors as ``BrightDataAPIError``."""
    try:
        yield
    except httpx.TimeoutException as exc:
        msg = f"Bright Data did not answer within {timeout:g} seconds."
        raise BrightDataAPIError(msg) from exc
    except httpx.RequestError as exc:
        msg = f"Could not reach the Bright Data API: {type(exc).__name__}: {_redact(str(exc), key)}"
        raise BrightDataAPIError(msg) from exc


def _require_success(response: httpx.Response, key: str) -> httpx.Response:
    if not response.is_success:
        raise BrightDataAPIError(_error_message(response, key), response.status_code)
    return response


def brightdata_request(
    method: str,
    path: str,
    *,
    api_key: Any,
    timeout: float = 60.0,
    params: dict[str, Any] | None = None,
    json: Any = None,
) -> httpx.Response:
    """Call the Bright Data API and return the successful response.

    Raises:
        BrightDataAPIError: On a missing or malformed key, a transport error, or a non-2xx status.
    """
    key = secret_value(api_key)
    headers = _auth_headers(key)
    base_url = REQUEST_BASE_URL if path == "/request" else API_BASE_URL
    with _transport_errors(key, timeout), httpx.Client(timeout=timeout, follow_redirects=False) as client:
        response = client.request(method, f"{base_url}{path}", params=params, json=json, headers=headers)
    return _require_success(response, key)


async def brightdata_get(path: str, *, api_key: Any, timeout: float, params: dict[str, Any]) -> httpx.Response:
    """Send a GET request like ``brightdata_request``, but one that can be cancelled.

    Raises:
        BrightDataAPIError: On a missing or malformed key, a transport error, or a non-2xx status.
    """
    key = secret_value(api_key)
    headers = _auth_headers(key)
    with _transport_errors(key, timeout):
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
            response = await client.request("GET", f"{API_BASE_URL}{path}", params=params, headers=headers)
    return _require_success(response, key)


def json_body(response: httpx.Response) -> Any:
    """Parse a response as JSON.

    Raises:
        BrightDataAPIError: When the body is not JSON.
    """
    try:
        return response.json()
    except ValueError as exc:
        msg = "Bright Data returned a response that is not JSON."
        raise BrightDataAPIError(msg) from exc


def _is_missing_zone(error: BrightDataAPIError) -> bool:
    return "zone_not_found" in str(error)


def _create_zone(name: str, *, api_key: Any, serp: bool) -> None:
    """Create a zone, treating one that already exists as success."""
    plan: dict[str, Any] = {"type": "unblocker", "serp": True} if serp else {"type": "unblocker"}
    try:
        brightdata_request(
            "POST",
            "/zone",
            api_key=api_key,
            timeout=30.0,
            json={"zone": {"name": name, "type": "unblocker"}, "plan": plan},
        )
    except BrightDataAPIError as exc:
        detail = str(exc).lower()
        if exc.status_code == 409 or "already exists" in detail or "duplicate" in detail:  # noqa: PLR2004
            return
        if exc.status_code not in {400, 403}:
            raise
        msg = (
            f"The Bright Data account has no {name!r} zone, and it could not be created. This needs an API key "
            "with admin permissions and, for Web Unlocker, a verified business email and a payment method on the "
            f"account. You can also enter an existing zone in the Zone field. ({exc})"
        )
        raise BrightDataAPIError(msg, exc.status_code) from exc


def zone_request(
    *, api_key: Any, zone: Any, default_zone: str, serp: bool, timeout: float, json: dict[str, Any]
) -> httpx.Response:
    """Send a request through a zone, creating the default zone when the account does not have it yet."""
    chosen = str(zone or "").strip()
    payload = {**json, "zone": chosen or default_zone, "format": "raw"}

    def send() -> httpx.Response:
        return brightdata_request("POST", "/request", api_key=api_key, timeout=timeout, json=payload)

    try:
        return send()
    except BrightDataAPIError as exc:
        if not _is_missing_zone(exc):
            raise
        if chosen:
            msg = f"The Bright Data zone {chosen!r} does not exist. Enter another zone, or clear the Zone field."
            raise BrightDataAPIError(msg, exc.status_code) from exc
    _create_zone(default_zone, api_key=api_key, serp=serp)
    # A new zone can take a few seconds to accept requests.
    for delay in _NEW_ZONE_RETRY_DELAYS_SECONDS:
        time.sleep(delay)
        try:
            return send()
        except BrightDataAPIError as exc:
            if not _is_missing_zone(exc):
                raise
    return send()
