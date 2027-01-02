"""Shared validation and HTTP plumbing for Faraz SMS components."""

from __future__ import annotations

import re
from typing import Any

import httpx

API_BASE_URL = "https://api.farazsms.com"
DOCUMENTATION_URL = "https://docs.farazsms.com"
API_KEY_INFO = "Your Faraz SMS API key. Create one in your account at https://farazsms.com."
_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


class FarazSmsError(Exception):
    """A validation or API error safe to return from a component."""


def normalize_phone(value: Any) -> str:
    phone = re.sub(r"[\s()-]", "", str(value or "").translate(_DIGITS))
    if phone.startswith("+98"):
        phone = "0" + phone[3:]
    elif phone.startswith("0098"):
        phone = "0" + phone[4:]
    elif re.fullmatch(r"989[0-9]{9}", phone):
        phone = "0" + phone[2:]
    elif re.fullmatch(r"9[0-9]{9}", phone):
        phone = "0" + phone
    if not re.fullmatch(r"09[0-9]{9}", phone):
        msg = "Faraz SMS recipients must be Iranian mobile numbers (09XXXXXXXXX)."
        raise FarazSmsError(msg)
    return phone


def send_settings(line_number: Any, number_format: Any) -> tuple[str, str]:
    line = str(line_number or "").strip().translate(_DIGITS)
    if not re.fullmatch(r"[0-9]+", line):
        msg = "Faraz SMS sender line must contain only digits."
        raise FarazSmsError(msg)
    fmt = str(number_format or "english")
    if fmt not in {"english", "persian"}:
        msg = "Faraz SMS number format must be english or persian."
        raise FarazSmsError(msg)
    return line, fmt


def _message(response: httpx.Response, key: str) -> str:
    try:
        body = response.json()
    except ValueError:
        detail = response.text.strip()
    else:
        detail = str(body.get("message") or body.get("error") or "") if isinstance(body, dict) else ""
    return detail.replace(key, "***")[:300]


async def farazsms_request(method: str, path: str, api_key: Any, payload: dict | None = None) -> dict:
    if hasattr(api_key, "get_secret_value"):
        api_key = api_key.get_secret_value()
    key = str(api_key or "").strip()
    if not key:
        msg = "Faraz SMS API key is required."
        raise FarazSmsError(msg)
    headers = {"Api-Key": key, "Accept": "application/json", "Content-Type": "application/json"}
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.request(method, API_BASE_URL + path, headers=headers, json=payload)
    except httpx.RequestError as exc:
        msg = f"Faraz SMS request failed: {type(exc).__name__}."
        raise FarazSmsError(msg) from exc
    if not response.is_success:
        detail = _message(response, key)
        msg = f"Faraz SMS HTTP error ({response.status_code})"
        if detail:
            msg += f": {detail}"
        raise FarazSmsError(msg)
    try:
        body = response.json()
    except ValueError as exc:
        msg = "Faraz SMS returned a response that is not JSON."
        raise FarazSmsError(msg) from exc
    if not isinstance(body, dict):
        msg = "Faraz SMS returned an unexpected response shape."
        raise FarazSmsError(msg)
    if body.get("status") != "success":
        raise FarazSmsError(_message(response, key) or "Faraz SMS reported an unsuccessful request.")
    return body
