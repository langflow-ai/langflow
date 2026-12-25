"""HTTP plumbing for the DarkEye bundle.

DarkEye (darkeye.io) has two products with a public API, and each one has its
own key:

* HaveIBeenRansom (``https://haveibeenransom.com``) is read through its metadata
  endpoints, which list the ransomware leaks, data breaches and leaks where an
  email address or a domain appears. The stealer endpoint is never called
  because it returns saved credentials.
* Breach House (``https://breach.house``) is read through its search endpoint,
  which returns ransomware victims, breaches, leads and stealer logs. The search
  is free text, so a record is kept only when it is about the exact email
  address or domain.

A product without a key is not queried, and a key is only sent to its own host.
Every record has the same flat shape, with ``product`` and ``category`` fields.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

HIBR = "HaveIBeenRansom"
BREACH_HOUSE = "Breach House"
PROVIDER = "DarkEye"

HIBR_URL = "https://haveibeenransom.com/api/metadata"
BREACH_HOUSE_URL = "https://breach.house/api/v1/search"
DOCUMENTATION_URL = "https://darkeye.io"
USER_AGENT = "Langflow/DarkEye"

DEFAULT_TIMEOUT_SECONDS = 30.0
DEFAULT_MAX_RECORDS = 100
MAX_RECORDS_LIMIT = 500
# HaveIBeenRansom pages read per lookup, and Breach House results asked per section.
HIBR_MAX_PAGES = 5
BREACH_HOUSE_LIMIT = 25

# HaveIBeenRansom labels each source with a leak_type; anything else is a leak.
HIBR_CATEGORIES = {"ransomware_leak": "ransomware", "traditional_breach": "breach"}
# Breach House returns one section per source.
BREACH_HOUSE_CATEGORIES = {
    "ransomware": "ransomware",
    "breaches": "breach",
    "leads": "leads",
    "stealers": "stealer",
}
SEARCH_TYPES = ["email", "domain"]
RECORD_FIELDS = ["provider", "product", "category", "id", "title", "website", "group", "country", "discovered"]

_MAX_TEXT = 512
_MATCH_TEXT = 4000

Record = dict[str, str]


class DarkEyeAPIError(Exception):
    """A product lookup failed; the message never contains the API key."""


@dataclass
class DarkEyeResult:
    """Records found for one email address or domain, plus per-product errors."""

    query: str = ""
    records: list[Record] = field(default_factory=list)
    products: list[str] = field(default_factory=list)
    errors: list[tuple[str, str]] = field(default_factory=list)
    truncated: bool = False


def secret_value(value: Any) -> str:
    """Unwrap a ``SecretStr``-like value into a stripped plain string (empty when unset)."""
    if hasattr(value, "get_secret_value"):
        value = value.get_secret_value()
    return str(value or "").strip()


def usable_key(value: Any) -> str:
    """Return the key, or an empty string when it is unset or holds anything but visible ASCII."""
    key = secret_value(value)
    if any(ord(ch) < 33 or ord(ch) > 126 for ch in key):  # noqa: PLR2004
        return ""
    return key


def clean_text(value: Any, limit: int = _MAX_TEXT) -> str:
    """Return single-line printable text, or "" for anything that is not text or a number."""
    if isinstance(value, bool) or not isinstance(value, str | int):
        return ""
    normalized = unicodedata.normalize("NFKC", str(value))
    printable = "".join(
        " " if ch.isspace() else ch for ch in normalized if ch.isspace() or unicodedata.category(ch)[0] != "C"
    )
    return " ".join(printable.split())[:limit]


def normalize_domain(value: str | None) -> str:
    """Return the lower-case ASCII form of a domain, or raise ``ValueError``."""
    msg = "Enter a domain, such as example.com."
    if not value:
        raise ValueError(msg)
    try:
        domain = value.strip().lower().rstrip(".").encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise ValueError(msg) from exc
    labels = domain.split(".")
    if len(domain) > 253 or len(labels) < 2 or labels[-1].isdigit():  # noqa: PLR2004
        raise ValueError(msg)
    for label in labels:
        if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label):
            raise ValueError(msg)
    return domain


def normalize_email(value: str | None) -> str:
    """Return the lower-case form of an email address, or raise ``ValueError``."""
    msg = "Enter an email address, such as name@example.com."
    if not value:
        raise ValueError(msg)
    email = value.strip().lower()
    local, _, domain = email.rpartition("@")
    if not local or "@" in local or any(ch.isspace() for ch in email):
        raise ValueError(msg)
    normalize_domain(domain)
    return email


def mentions_email(texts: list[str], email: str) -> bool:
    # "bob@example.com" must not match "xbob@example.com", "a!bob@example.com" or "bob@example.com.au".
    pattern = r"(?<![\w.!#$%&'*+/=?^`{|}~@-])" + re.escape(email) + r"(?![\w@+-]|\.\w)"
    return any(re.search(pattern, text, re.IGNORECASE) for text in texts)


def matches_domain(record: Record, domain: str) -> bool:
    website = record["website"]
    if website:
        try:
            parsed = urlsplit(website if "://" in website else "//" + website)
            host = normalize_domain(parsed.hostname)
        except ValueError:
            return False
        return host == domain or host.endswith("." + domain)
    pattern = r"(?<![\w-])" + re.escape(domain) + r"(?![\w-]|\.\w)"
    return re.search(pattern, record["title"].lower()) is not None


def build_record(product: str, category: str, item: dict[str, Any]) -> Record:
    """Keep the listing metadata only; nothing else in the item is read."""
    return {
        "provider": PROVIDER,
        "product": product,
        "category": category,
        "id": clean_text(item.get("id_source") or item.get("victim_id") or item.get("id")),
        "title": clean_text(item.get("post_title") or item.get("name")),
        "website": clean_text(item.get("website")),
        "group": clean_text(item.get("group_name")),
        "country": clean_text(item.get("country")),
        "discovered": clean_text(item.get("discovered"))[:10],
    }


def _get(client: httpx.Client, url: str, key: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    headers = {"Authorization": f"Bearer {key}", "Accept": "application/json", "User-Agent": USER_AGENT}
    try:
        response = client.get(url, params=params, headers=headers)
    except httpx.TimeoutException as exc:
        msg = "the request timed out"
        raise DarkEyeAPIError(msg) from exc
    except httpx.RequestError as exc:
        msg = f"the request failed ({type(exc).__name__})"
        raise DarkEyeAPIError(msg) from exc
    code = response.status_code
    if code in {401, 403}:
        msg = f"HTTP {code} (check the API key and plan)"
        raise DarkEyeAPIError(msg)
    if code == 429:  # noqa: PLR2004
        msg = "HTTP 429 (rate or daily limit reached)"
        raise DarkEyeAPIError(msg)
    if code != 200:  # noqa: PLR2004
        msg = f"HTTP {code}"
        raise DarkEyeAPIError(msg)
    try:
        data = response.json()
    except ValueError as exc:
        msg = "the response is not JSON"
        raise DarkEyeAPIError(msg) from exc
    if not isinstance(data, dict) or data.get("success") is False or "error" in data:
        msg = "unexpected response"
        raise DarkEyeAPIError(msg)
    return data


def _hibr(client: httpx.Client, term: str, kind: str, key: str, max_records: int) -> tuple[list[Record], bool]:
    base = f"{HIBR_URL}/{kind}/{quote(term, safe='')}"
    records: list[Record] = []
    seen: set[str] = set()
    for page in range(1, HIBR_MAX_PAGES + 1):
        data = _get(client, base if page == 1 else f"{base}/{page}", key)
        items = data.get("sources") if "sources" in data else data.get("results")
        pagination = data.get("pagination")
        has_next = data.get("has_next")
        if has_next is None and isinstance(pagination, dict):
            has_next = pagination.get("has_next")
        if (
            not isinstance(items, list)
            or not isinstance(has_next, bool)
            or any(not isinstance(item, dict) for item in items)
        ):
            msg = "unexpected response"
            raise DarkEyeAPIError(msg)
        for item in items:
            category = HIBR_CATEGORIES.get(clean_text(item.get("leak_type")), "leak")
            record = build_record(HIBR, category, item)
            if not any(record[name] for name in ("id", "title", "website")):
                msg = "unexpected response"
                raise DarkEyeAPIError(msg)
            identity = record["id"] or json.dumps(record, sort_keys=True)
            if identity in seen:
                continue
            seen.add(identity)
            if len(records) >= max_records:
                return records, True
            records.append(record)
        if not has_next:
            return records, False
    return records, True


def _breach_house(client: httpx.Client, term: str, kind: str, key: str, max_records: int) -> tuple[list[Record], bool]:
    data = _get(client, BREACH_HOUSE_URL, key, {"q": term, "limit": BREACH_HOUSE_LIMIT})
    records: list[Record] = []
    seen: set[tuple[str, str]] = set()
    truncated = False
    for source, category in BREACH_HOUSE_CATEGORIES.items():
        section = data.get(source)
        total = None
        if isinstance(section, dict):
            total, section = section.get("total"), section.get("results")
        if not isinstance(section, list) or any(not isinstance(item, dict) for item in section):
            msg = "unexpected response"
            raise DarkEyeAPIError(msg)
        if isinstance(total, int) and not isinstance(total, bool):
            truncated |= total > len(section)
        else:
            truncated |= len(section) >= BREACH_HOUSE_LIMIT
        for item in section:
            record = build_record(BREACH_HOUSE, category, item)
            if kind == "email":
                texts = [
                    clean_text(item.get(name), _MATCH_TEXT)
                    for name in ("post_title", "name", "website", "description", "meta_description")
                ]
                if not mentions_email(texts, term):
                    continue
            elif not matches_domain(record, term):
                continue
            identity = (category, record["id"] or json.dumps(record, sort_keys=True))
            if identity in seen:
                continue
            seen.add(identity)
            if len(records) >= max_records:
                return records, True
            records.append(record)
    return records, truncated


def darkeye_search(
    value: str,
    kind: str,
    *,
    hibr_api_key: Any = None,
    breach_house_api_key: Any = None,
    max_records: int = DEFAULT_MAX_RECORDS,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> DarkEyeResult:
    """Look up one email address (``kind="email"``) or domain (``kind="domain"``) in every product with a key.

    Raises:
        ValueError: When the kind is unknown or the value is not a valid email address or domain.
    """
    if kind == "domain":
        term = normalize_domain(value)
    elif kind == "email":
        term = normalize_email(value)
    else:
        msg = f"Unsupported search type: {kind}"
        raise ValueError(msg)

    keys = {HIBR: usable_key(hibr_api_key), BREACH_HOUSE: usable_key(breach_house_api_key)}
    fetchers = {HIBR: _hibr, BREACH_HOUSE: _breach_house}
    result = DarkEyeResult(query=term)
    for product, key in keys.items():
        if not key:
            continue
        try:
            # One client per product and no redirects, so a key only goes to its own host.
            with httpx.Client(timeout=timeout, follow_redirects=False) as client:
                records, truncated = fetchers[product](client, term, kind, key, max_records)
        except DarkEyeAPIError as exc:
            result.errors.append((product, str(exc)))
        else:
            result.products.append(product)
            result.records.extend(records)
            result.truncated |= truncated
    return result
