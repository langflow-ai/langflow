"""Bright Data Web Scraper API calls and the public scraper catalog."""

from __future__ import annotations

import asyncio
import re
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from urllib.parse import quote, urlsplit

import httpx
from lfx.schema.data import Data

from lfx_bundles.brightdata.brightdata_common import (
    DOCUMENTATION_URL,
    BrightDataAPIError,
    brightdata_get,
    brightdata_request,
    json_body,
    text_value,
)

CATALOG_URL = f"{DOCUMENTATION_URL}/scrapers.json"
POLL_INTERVAL_SECONDS = 5.0
REQUEST_TIMEOUT_SECONDS = 60.0

_CATALOG_TTL_SECONDS = 60 * 60
_DISCOVER_PREFIX = "discover_by_"
_SCRAPER_ID = re.compile(r"\bgd_[a-z0-9]+\b")
_PENDING_STATUSES = {"starting", "running", "building", "collecting", "digesting"}
# Shown first when a search is empty or several scrapers match equally well.
_POPULAR_DOMAINS = [
    "amazon.com",
    "linkedin.com",
    "instagram.com",
    "tiktok.com",
    "youtube.com",
    "google.com",
    "facebook.com",
    "x.com",
    "reddit.com",
    "walmart.com",
    "zillow.com",
    "indeed.com",
]

_catalog_cache: dict[str, Any] = {"scrapers": [], "loaded_at": 0.0}


def load_catalog() -> list[dict[str, Any]]:
    """Return the public scraper catalog, cached for an hour. A stale copy is used when a refresh fails."""
    cached = _catalog_cache["scrapers"]
    if cached and time.monotonic() - _catalog_cache["loaded_at"] < _CATALOG_TTL_SECONDS:
        return cached
    try:
        response = httpx.get(CATALOG_URL, timeout=30.0)
        response.raise_for_status()
        entries = response.json()["scrapers"]
        scrapers = [
            {
                "scraper_id": entry["dataset_id"],
                "name": text_value(entry.get("name")),
                "domain": text_value(entry.get("domain")),
                "methods": [method for method in entry.get("collection_methods") or [] if isinstance(method, str)],
            }
            for entry in entries
            if isinstance(entry, dict) and text_value(entry.get("dataset_id"))
        ]
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        if cached:
            return cached
        msg = f"The Bright Data scraper catalog could not be loaded ({type(exc).__name__}). Try again."
        raise BrightDataAPIError(msg) from exc
    if not scrapers:
        if cached:
            return cached
        msg = "The Bright Data scraper catalog came back empty. Try again."
        raise BrightDataAPIError(msg)
    _catalog_cache.update(scrapers=scrapers, loaded_at=time.monotonic())
    return scrapers


def _search_words(query: str) -> list[str]:
    words = []
    for word in query.lower().split():
        host = word
        if "://" in word:
            try:
                host = urlsplit(word).hostname or ""
            except ValueError:
                host = ""
        words.append(host.removeprefix("www."))
    return [word for word in words if word]


def _score(scraper: dict[str, Any], words: list[str]) -> int:
    """Rate a scraper: a match at the start of the site name counts most, and matching every word adds one."""
    domain = scraper["domain"]
    name = f"{scraper['name']} {scraper['scraper_id']}".lower()
    points = []
    for word in words:
        if domain.startswith(word) or f".{word}" in domain:
            points.append(2)
        else:
            points.append(1 if word in domain or word in name else 0)
    return sum(points) + (1 if all(points) else 0)


def _popularity(scraper: dict[str, Any]) -> tuple[int, int, str]:
    domain = scraper["domain"]
    rank = _POPULAR_DOMAINS.index(domain) if domain in _POPULAR_DOMAINS else len(_POPULAR_DOMAINS)
    return rank, len(scraper["name"]), scraper["name"]


def search_catalog(query: str, limit: int) -> list[dict[str, Any]]:
    """Return the scrapers that best match a site or data type, or the popular ones for an empty query."""
    catalog = load_catalog()
    words = _search_words(query)
    if not words:
        return sorted((s for s in catalog if s["domain"] in _POPULAR_DOMAINS), key=_popularity)[:limit]
    # Fall back to the singular for a word that matches nothing, such as "jobs" for a scraper named "job".
    words = [word if any(_score(s, [word]) for s in catalog) else word.removesuffix("s") for word in words]
    scored = [(_score(scraper, words), scraper) for scraper in catalog]
    best = max(score for score, _ in scored)
    matches = [(score, scraper) for score, scraper in scored if score > 0 and score * 2 >= best]
    matches.sort(key=lambda match: (-match[0], _popularity(match[1])))
    return [scraper for _, scraper in matches[:limit]]


def scraper_label(scraper: dict[str, Any]) -> str:
    """Name a scraper for a dropdown. The ID keeps labels unique and is read back by ``parse_scraper_id``."""
    return f"{scraper['name']} ({scraper['domain']}) {scraper['scraper_id']}"


def parse_scraper_id(value: Any) -> str:
    """Read the scraper ID out of a dropdown label or a bare ID."""
    match = _SCRAPER_ID.search(str(value or ""))
    if not match:
        msg = "Choose a scraper, or enter a scraper ID that starts with gd_."
        raise BrightDataAPIError(msg, 400)
    return match.group()


def scraper_methods(api_key: Any, scraper_id: str) -> dict[str, dict[str, Any]]:
    """Return the scraper's collection methods with their input fields and a sample input."""
    not_found = f"No Bright Data scraper has the ID {scraper_id!r}."
    try:
        response = brightdata_request(
            "GET", "/datasets/v3/scrapers", api_key=api_key, timeout=30.0, params={"dataset_id": scraper_id}
        )
    except BrightDataAPIError as exc:
        if exc.status_code == 404:  # noqa: PLR2004
            raise BrightDataAPIError(not_found, 404) from exc
        raise
    body = json_body(response)
    candidates = body if isinstance(body, list) else [body]
    details = next((item for item in candidates if isinstance(item, dict) and item.get("id") == scraper_id), None)
    methods = details.get("scrapers") if details else None
    if not isinstance(methods, dict) or not methods:
        raise BrightDataAPIError(not_found, 404)
    return {
        name: {
            "input_fields": [
                {
                    "name": field.get("name"),
                    "type": field.get("type") or "text",
                    "required": bool(field.get("required")),
                }
                for field in spec.get("input_schema") or []
                if isinstance(field, dict) and field.get("name")
            ],
            "sample_input": [item for item in spec.get("sample_input") or [] if isinstance(item, dict)][:1],
        }
        for name, spec in methods.items()
        if isinstance(spec, dict)
    }


FIELDS_INFO = (
    "Optional. The record fields to return, separated by commas, such as title, final_price, rating. "
    "When empty, every field is returned, and one record can be very long. If a name does not exist, "
    "the result lists the available ones."
)


def start_run(*, api_key: Any, scraper_id: str, method: str, inputs: list[dict[str, Any]], limit_per_input: int) -> str:
    """Start a scraper run and return its snapshot ID."""
    params: dict[str, Any] = {"dataset_id": scraper_id, "include_errors": "true"}
    if method.startswith(_DISCOVER_PREFIX):
        params["type"] = "discover_new"
        params["discover_by"] = method.removeprefix(_DISCOVER_PREFIX)
        params["limit_per_input"] = str(limit_per_input)
    body = json_body(brightdata_request("POST", "/datasets/v3/trigger", api_key=api_key, params=params, json=inputs))
    snapshot_id = text_value(body.get("snapshot_id")) if isinstance(body, dict) else ""
    if not snapshot_id:
        msg = (
            "Bright Data accepted the run but returned no snapshot ID. "
            "Check the run in the Bright Data control panel before trying again."
        )
        raise BrightDataAPIError(msg)
    return snapshot_id


def _result(snapshot_id: str, status: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    errors = [row for row in rows if row.get("error") or row.get("error_code")]
    records = [row for row in rows if not (row.get("error") or row.get("error_code"))]
    return {
        "snapshot_id": snapshot_id,
        "status": status,
        "record_count": len(records),
        "error_count": len(errors),
        "records": records,
        "errors": errors,
    }


def _snapshot_request(snapshot_id: str) -> tuple[str, dict[str, Any]]:
    return f"/datasets/v3/snapshot/{quote(snapshot_id, safe='')}", {"format": "json"}


def _read_run(snapshot_id: str, response: httpx.Response) -> dict[str, Any]:
    if response.status_code == 202:  # noqa: PLR2004
        return _result(snapshot_id, "running", [])
    body = json_body(response)
    # A run with one record can answer with a bare object, and a pending run with only its status.
    status = text_value(body.get("status")) if isinstance(body, dict) else ""
    if status in _PENDING_STATUSES:
        return _result(snapshot_id, "running", [])
    if status == "failed":
        msg = f"The scraper run {snapshot_id} failed. Check its inputs, then run the scraper again."
        raise BrightDataAPIError(msg, 400)
    rows = body if isinstance(body, list) else [body]
    return _result(snapshot_id, "ready", [row for row in rows if isinstance(row, dict)])


def get_run(api_key: Any, snapshot_id: str) -> dict[str, Any]:
    """Return the state of a run, with its records once it is ready."""
    path, params = _snapshot_request(snapshot_id)
    return _read_run(snapshot_id, brightdata_request("GET", path, api_key=api_key, params=params))


def get_run_within(api_key: Any, snapshot_id: str, seconds: float) -> dict[str, Any]:
    """Return the state of a run, or a running state when the whole answer takes longer than ``seconds``.

    An httpx timeout applies to each read, so a response that arrives slowly can outlast it. This
    cancels the request at the limit, which also closes its connection.
    """
    path, params = _snapshot_request(snapshot_id)

    async def fetch() -> httpx.Response:
        timeout = min(seconds, REQUEST_TIMEOUT_SECONDS)
        return await asyncio.wait_for(brightdata_get(path, api_key=api_key, timeout=timeout, params=params), seconds)

    try:
        # The caller's thread may already run an event loop, so the request gets a thread of its own.
        with ThreadPoolExecutor(max_workers=1) as pool:
            response = pool.submit(asyncio.run, fetch()).result()
    except asyncio.TimeoutError:
        return _result(snapshot_id, "running", [])
    return _read_run(snapshot_id, response)


def wait_for_run(api_key: Any, snapshot_id: str, wait_seconds: float) -> dict[str, Any]:
    """Poll a run until it is ready or the wait is over, and return its latest state."""
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() + POLL_INTERVAL_SECONDS <= deadline:
        time.sleep(POLL_INTERVAL_SECONDS)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            run = get_run_within(api_key, snapshot_id, remaining)
        except BrightDataAPIError as exc:
            if exc.is_temporary:
                continue
            if snapshot_id in str(exc):
                raise
            # The run is already billed: name it, so it is read again rather than started again.
            msg = f"{exc} The run was started as {snapshot_id}: read it with Bright Data Scraper Results."
            raise BrightDataAPIError(msg, exc.status_code) from exc
        if run["status"] == "ready":
            return run
    return _result(snapshot_id, "running", [])


def select_fields(run: dict[str, Any], fields: Any) -> dict[str, Any]:
    """Keep only the named record fields, listing the valid names when one does not exist."""
    names = list(dict.fromkeys(name.strip() for name in str(fields or "").split(",") if name.strip()))
    records = run["records"]
    if not names or not records:
        return run
    available = list(dict.fromkeys(name for record in records for name in record))
    selected = {**run, "records": [{name: record[name] for name in names if name in record} for record in records]}
    unknown = [name for name in names if name not in available]
    if unknown:
        selected["unknown_fields"] = unknown
        selected["available_fields"] = available
    return selected


def run_to_data(run: dict[str, Any], fields: Any = "") -> Data:
    """Wrap a run in a ``Data``, saying what to do while it is still collecting.

    ``Data`` keeps its text inside ``data``, so the records are not repeated as
    text: an agent would read, and pay for, every record twice.
    """
    if run["status"] == "ready":
        return Data(data=select_fields(run, fields))
    message = (
        f"The run {run['snapshot_id']} is still collecting. Read it with Bright Data Scraper Results "
        "in a minute. Do not start it again: that would be billed twice."
    )
    return Data(data={**run, "message": message}, text_key="message")
