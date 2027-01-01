"""Shared HTTP client helpers for the AnySearch components.

Implements the REST API contract from https://api.anysearch.com:
- POST /v1/search (general and vertical search)
- GET  /v1/domains and GET /v1/sub-domains (live directory)
- POST /v1/extract (page content extraction)

Errors are always raised as :class:`AnySearchAPIError` (with the HTTP status,
business error code and server ``request_id`` when available) so callers never
mistake a failed request for an empty result set.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import threading
import time
from collections import OrderedDict
from functools import lru_cache
from importlib import metadata
from typing import TYPE_CHECKING, Any

import httpx

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

API_BASE_URL = "https://api.anysearch.com"
SEARCH_PATH = "/v1/search"
EXTRACT_PATH = "/v1/extract"
DOMAINS_PATH = "/v1/domains"
SUB_DOMAINS_PATH = "/v1/sub-domains"

DEFAULT_MAX_RESULTS = 10
MIN_MAX_RESULTS = 1
MAX_MAX_RESULTS = 10
MAX_BATCH_SIZE = 5
DEFAULT_TIMEOUT = 15.0
API_KEY_ENV_VAR = "ANYSEARCH_API_KEY"
SEARCH_RESULT_COLUMNS = ["title", "url", "snippet", "content"]
DIRECTORY_CACHE_TTL_SECONDS = 300.0
MAX_DIRECTORY_CACHE_ENTRIES = 64

_directory_cache: OrderedDict[tuple[str, ...], tuple[float, list[dict[str, Any]], str]] = OrderedDict()
_directory_cache_lock = threading.Lock()


class AnySearchAPIError(RuntimeError):
    """Raised when an AnySearch request fails or returns a business error."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: Any = None,
        request_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.request_id = request_id


@lru_cache(maxsize=1)
def client_header() -> str:
    """Return the ``X-Anysearch-Client`` value for Langflow."""
    version = "dev"
    for distribution in ("langflow", "lfx"):
        try:
            version = metadata.version(distribution)
            break
        except metadata.PackageNotFoundError:
            continue
    return f"langflow/{version}"


def resolve_api_key(api_key: Any = None) -> str:
    """Resolve the optional API key from the input or environment.

    Returns an empty string when neither is configured; callers must not send an
    Authorization header in that case.
    """
    if api_key is not None and hasattr(api_key, "get_secret_value"):
        api_key = api_key.get_secret_value()
    if api_key is not None and not isinstance(api_key, str):
        api_key = str(api_key)
    key = (api_key or "").strip()
    if not key:
        key = os.getenv(API_KEY_ENV_VAR, "").strip()
    return key


def build_headers(api_key: Any = None) -> dict[str, str]:
    """Build request headers, omitting Authorization for anonymous access."""
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "X-Anysearch-Client": client_header(),
    }
    key = resolve_api_key(api_key)
    if key:
        headers["Authorization"] = f"Bearer {key}"
    return headers


def as_text(value: Any) -> str:
    """Coerce a Langflow input value (str, Message, Data) to text."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if hasattr(value, "text"):
        return str(value.text)
    return str(value)


def clamp_max_results(value: Any) -> int:
    """Clamp ``max_results`` to the AnySearch range of 1-10 (default 10)."""
    if isinstance(value, str):
        value = value.strip()
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_MAX_RESULTS
    return max(MIN_MAX_RESULTS, min(number, MAX_MAX_RESULTS))


def clear_directory_cache() -> None:
    """Clear the in-memory directory cache (used by tests)."""
    with _directory_cache_lock:
        _directory_cache.clear()


def _credential_fingerprint(api_key: Any = None) -> str:
    key = resolve_api_key(api_key)
    return hashlib.sha256(key.encode()).hexdigest() if key else ""


def _evict_expired_directory_cache_locked(now: float) -> None:
    expired_keys = [key for key, entry in _directory_cache.items() if entry[0] <= now]
    for key in expired_keys:
        _directory_cache.pop(key, None)


async def _cached_directory(
    key: tuple[str, ...],
    loader: Callable[[], Awaitable[tuple[list[dict[str, Any]], str]]],
) -> tuple[list[dict[str, Any]], str]:
    now = time.monotonic()
    with _directory_cache_lock:
        _evict_expired_directory_cache_locked(now)
        entry = _directory_cache.get(key)
        if entry is not None:
            _directory_cache.move_to_end(key)
            return entry[1], entry[2]
    items, request_id = await loader()
    now = time.monotonic()
    with _directory_cache_lock:
        _evict_expired_directory_cache_locked(now)
        _directory_cache[key] = (now + DIRECTORY_CACHE_TTL_SECONDS, items, request_id)
        _directory_cache.move_to_end(key)
        while len(_directory_cache) > MAX_DIRECTORY_CACHE_ENTRIES:
            _directory_cache.popitem(last=False)
    return items, request_id


async def request_json(
    method: str,
    path: str,
    *,
    params: Any = None,
    payload: dict[str, Any] | None = None,
    api_key: Any = None,
    timeout: float = DEFAULT_TIMEOUT,
    base_url: str = API_BASE_URL,
) -> dict[str, Any]:
    """Perform an AnySearch request and validate HTTP + business status."""
    url = f"{base_url.rstrip('/')}{path}"
    headers = build_headers(api_key)
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.request(method, url, params=params, json=payload, headers=headers)
    except httpx.TimeoutException as exc:
        msg = f"AnySearch request timed out after {timeout}s ({method} {path}): {exc}"
        raise AnySearchAPIError(msg) from exc
    except httpx.HTTPError as exc:
        msg = f"AnySearch request failed ({method} {path}): {exc}"
        raise AnySearchAPIError(msg) from exc

    request_id = response.headers.get("x-request-id")
    try:
        data = response.json()
    except ValueError as exc:
        msg = (
            f"AnySearch returned a non-JSON response (HTTP {response.status_code}, "
            f"request_id={request_id or 'unknown'}): {response.text[:200]}"
        )
        raise AnySearchAPIError(msg, status_code=response.status_code, request_id=request_id) from exc

    if not isinstance(data, dict):
        msg = f"AnySearch returned an unexpected response type (HTTP {response.status_code})"
        raise AnySearchAPIError(msg, status_code=response.status_code, request_id=request_id)

    request_id = str(data.get("request_id") or request_id or "") or None
    if request_id and not data.get("request_id"):
        data["request_id"] = request_id
    code = data.get("code", 0)
    if not response.is_success or code != 0:
        reason = data.get("error_message") or data.get("message") or response.reason_phrase or "request failed"
        error_code = data.get("error_code") or code or response.status_code
        msg = (
            f"AnySearch API error [{error_code}] (HTTP {response.status_code}): {reason} "
            f"(request_id={request_id or 'unknown'})"
        )
        raise AnySearchAPIError(
            msg,
            status_code=response.status_code,
            code=error_code,
            request_id=request_id,
        )
    return data


def _validate_data_object(document: dict[str, Any], endpoint: str, request_id: str | None = None) -> dict[str, Any]:
    data = document.get("data")
    if not isinstance(data, dict):
        msg = f"AnySearch {endpoint} returned an unexpected payload: missing data object"
        if request_id:
            msg += f" (request_id={request_id})"
        raise AnySearchAPIError(msg, request_id=request_id)
    return data


def _validate_list(value: Any, field: str, endpoint: str, request_id: str | None = None) -> list[Any]:
    if not isinstance(value, list):
        msg = f"AnySearch {endpoint} returned an unexpected payload: {field} is not a list"
        if request_id:
            msg += f" (request_id={request_id})"
        raise AnySearchAPIError(msg, request_id=request_id)
    return value


async def get_domains(
    api_key: Any = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> tuple[list[dict[str, Any]], str]:
    """Fetch the live domain directory from ``GET /v1/domains``."""

    async def load() -> tuple[list[dict[str, Any]], str]:
        document = await request_json("GET", DOMAINS_PATH, api_key=api_key, timeout=timeout)
        request_id = str(document.get("request_id") or "")
        data = _validate_data_object(document, DOMAINS_PATH, request_id or None)
        domains = _validate_list(data.get("domains"), "data.domains", DOMAINS_PATH, request_id or None)
        return [item for item in domains if isinstance(item, dict)], request_id

    return await _cached_directory(("domains", _credential_fingerprint(api_key)), load)


async def get_sub_domains(
    domains: list[str] | str,
    api_key: Any = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> tuple[list[dict[str, Any]], str]:
    """Fetch sub-domains and parameter schemas from ``GET /v1/sub-domains``."""
    if isinstance(domains, str):
        domains = [part.strip() for part in domains.replace("\n", ",").split(",") if part.strip()]
    cleaned = [str(domain).strip() for domain in domains if str(domain).strip()]
    if not cleaned:
        msg = "At least one AnySearch domain is required to load sub-domains."
        raise ValueError(msg)
    params = [("domain", domain) for domain in cleaned]

    async def load() -> tuple[list[dict[str, Any]], str]:
        document = await request_json("GET", SUB_DOMAINS_PATH, params=params, api_key=api_key, timeout=timeout)
        request_id = str(document.get("request_id") or "")
        data = _validate_data_object(document, SUB_DOMAINS_PATH, request_id or None)
        items = _validate_list(data.get("domains"), "data.domains", SUB_DOMAINS_PATH, request_id or None)
        return [item for item in items if isinstance(item, dict)], request_id

    return await _cached_directory(("sub_domains", *cleaned, _credential_fingerprint(api_key)), load)


async def get_sub_domain_schema(
    sub_domain: str,
    api_key: Any = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> tuple[dict[str, Any], str]:
    """Look up a sub-domain schema in the live directory (never hard-coded)."""
    sub_domain = str(sub_domain).strip()
    if not sub_domain:
        msg = "AnySearch sub-domain is required."
        raise ValueError(msg)
    domain = sub_domain.split(".", 1)[0]
    domains, request_id = await get_sub_domains([domain], api_key=api_key, timeout=timeout)
    for domain_entry in domains:
        for item in domain_entry.get("sub_domains") or []:
            if isinstance(item, dict) and item.get("sub_domain") == sub_domain:
                return item, request_id
    msg = f"AnySearch sub-domain '{sub_domain}' was not found in the live directory for domain '{domain}'."
    raise ValueError(msg)


def _normalize_vertical_params(
    schema: dict[str, Any],
    params: dict[str, Any] | str | None,
) -> dict[str, Any]:
    if params is None:
        provided: dict[str, Any] = {}
    elif isinstance(params, str):
        raw = params.strip()
        if not raw:
            provided = {}
        else:
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError as exc:
                msg = f"AnySearch sub-domain parameters must be valid JSON: {exc}"
                raise ValueError(msg) from exc
            if not isinstance(parsed, dict):
                msg = "AnySearch sub-domain parameters must be a JSON object."
                raise ValueError(msg)
            provided = parsed
    elif isinstance(params, dict):
        provided = params
    else:
        msg = "AnySearch sub-domain parameters must be a dictionary."
        raise ValueError(msg)

    cleaned: dict[str, Any] = {}
    for name, value in provided.items():
        if value is None:
            continue
        if isinstance(value, str) and not value.strip():
            continue
        cleaned[str(name)] = value

    schema_params = schema.get("params") or {}
    if not isinstance(schema_params, dict):
        schema_params = {}
    for name, meta in schema_params.items():
        required = bool(meta.get("required")) if isinstance(meta, dict) else False
        if required and name not in cleaned:
            # Required keys must always be present; use "" when not applicable.
            cleaned[name] = ""
    return cleaned


async def build_vertical_params(
    sub_domain: str,
    params: dict[str, Any] | str | None = None,
    *,
    api_key: Any = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Validate params against the live sub-domain schema and fill required keys."""
    schema, _request_id = await get_sub_domain_schema(sub_domain, api_key=api_key, timeout=timeout)
    return _normalize_vertical_params(schema, params)


def _normalize_search_results(document: dict[str, Any]) -> tuple[list[dict[str, str]], str]:
    request_id = str(document.get("request_id") or "")
    data = _validate_data_object(document, SEARCH_PATH, request_id or None)
    raw_results = _validate_list(data.get("results"), "data.results", SEARCH_PATH, request_id or None)
    results: list[dict[str, str]] = []
    for item in raw_results:
        if not isinstance(item, dict):
            continue
        results.append(
            {
                "title": str(item.get("title") or ""),
                "url": str(item.get("url") or ""),
                "snippet": str(item.get("snippet") or ""),
                "content": str(item.get("content") or ""),
            }
        )
    return results, request_id


async def search(
    query: str,
    *,
    max_results: Any = DEFAULT_MAX_RESULTS,
    api_key: Any = None,
    tag: str | None = None,
    params: dict[str, Any] | None = None,
    zone: str | None = None,
    language: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> tuple[list[dict[str, str]], str]:
    """Run ``POST /v1/search`` and return normalized results and request_id."""
    query = as_text(query).strip()
    if not query:
        msg = "AnySearch search query cannot be empty."
        raise ValueError(msg)
    payload: dict[str, Any] = {
        "query": query,
        "max_results": clamp_max_results(max_results),
    }
    if tag:
        payload["tag"] = str(tag).strip()
        payload["params"] = params or {}
    if zone and str(zone).strip():
        payload["zone"] = str(zone).strip()
    if language and str(language).strip():
        payload["language"] = str(language).strip()
    document = await request_json("POST", SEARCH_PATH, payload=payload, api_key=api_key, timeout=timeout)
    return _normalize_search_results(document)


async def extract(
    url: str,
    *,
    api_key: Any = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> tuple[dict[str, str], str]:
    """Run ``POST /v1/extract`` and return url/title/content plus request_id."""
    url = as_text(url).strip()
    if not url:
        msg = "AnySearch extract URL cannot be empty."
        raise ValueError(msg)
    document = await request_json("POST", EXTRACT_PATH, payload={"url": url}, api_key=api_key, timeout=timeout)
    request_id = str(document.get("request_id") or "")
    data = _validate_data_object(document, EXTRACT_PATH, request_id or None)
    content = data.get("content")
    if not isinstance(content, str):
        msg = "AnySearch /v1/extract returned an unexpected payload: data.content is missing"
        if request_id:
            msg += f" (request_id={request_id})"
        raise AnySearchAPIError(msg, request_id=request_id or None)
    return (
        {
            "url": str(data.get("url") or url),
            "title": str(data.get("title") or ""),
            "content": content,
        },
        request_id,
    )


def parse_queries(raw: Any) -> list[str]:
    """Parse a multiline/JSON-list input into 1-5 non-empty queries."""
    if isinstance(raw, list | tuple):
        queries = [str(item).strip() for item in raw if str(item).strip()]
        if not queries:
            msg = "AnySearch batch search requires at least one query."
            raise ValueError(msg)
        if len(queries) > MAX_BATCH_SIZE:
            msg = f"AnySearch batch search supports at most {MAX_BATCH_SIZE} queries; got {len(queries)}."
            raise ValueError(msg)
        return queries
    text = as_text(raw).strip()
    if not text:
        queries = []
    elif text.startswith("["):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            msg = f"AnySearch batch queries must be one query per line or a JSON array: {exc}"
            raise ValueError(msg) from exc
        if not isinstance(parsed, list):
            msg = "AnySearch batch queries must be one query per line or a JSON array."
            raise ValueError(msg)
        queries = [str(item).strip() for item in parsed if str(item).strip()]
    else:
        queries = [line.strip() for line in text.splitlines() if line.strip()]
    if not queries:
        msg = "AnySearch batch search requires at least one query."
        raise ValueError(msg)
    if len(queries) > MAX_BATCH_SIZE:
        msg = f"AnySearch batch search supports at most {MAX_BATCH_SIZE} queries; got {len(queries)}."
        raise ValueError(msg)
    return queries


async def batch_search(
    queries: list[str] | str,
    *,
    max_results: Any = DEFAULT_MAX_RESULTS,
    api_key: Any = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> list[dict[str, Any]]:
    """Run 1-5 ``POST /v1/search`` requests in parallel.

    Each item is ``{"query", "results", "request_id", "error"}``. A failure in
    one request is recorded on that item and never discards the other results.
    """
    query_list = parse_queries(queries)

    async def run_one(query: str) -> dict[str, Any]:
        try:
            results, request_id = await search(
                query,
                max_results=max_results,
                api_key=api_key,
                timeout=timeout,
            )
        except AnySearchAPIError as exc:
            return {"query": query, "results": [], "request_id": exc.request_id, "error": str(exc)}
        except Exception as exc:  # noqa: BLE001 - preserve per-query failures in batch output
            return {"query": query, "results": [], "request_id": None, "error": f"{type(exc).__name__}: {exc}"}
        return {"query": query, "results": results, "request_id": request_id, "error": None}

    return list(await asyncio.gather(*(run_one(query) for query in query_list)))
