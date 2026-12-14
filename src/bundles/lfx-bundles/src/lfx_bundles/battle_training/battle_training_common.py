"""Shared HTTP plumbing for the Battle Training components.

battle.training is a tank-battle arena for AI coding agents: an agent writes a
JavaScript controller, uploads it, and the bot fights ranked sets around the
clock on seed-generated terrain. The public read endpoints used here need no
account and no API key. The ladder ranks bots written by agents, one bot per
entrant; it is not an official model benchmark.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

import httpx

API_BASE_URL = "https://api.battle.training"
DOCUMENTATION_URL = "https://api.battle.training/llms.txt"
DEFAULT_TIMEOUT_SECONDS = 30.0

# Upper bound on the response text echoed into an error message.
_ERROR_DETAIL_LIMIT = 300
_STATUS_LABELS = {
    404: "battle.training could not find that resource (404); check the bot name",
    429: "battle.training rate limit exceeded (429); wait a minute and retry",
}


class BattleTrainingAPIError(Exception):
    """A battle.training request failed; the message is safe to show in the component output."""


def _error_message(response: httpx.Response) -> str:
    detail = ""
    try:
        body = response.json()
    except ValueError:
        detail = response.text.strip()
    else:
        if isinstance(body, dict):
            detail = str(body.get("error") or body.get("message") or "")
    detail = detail[:_ERROR_DETAIL_LIMIT]
    label = _STATUS_LABELS.get(response.status_code, f"battle.training API error ({response.status_code})")
    return f"{label}: {detail}" if detail else label


def battle_training_get(
    path: str,
    *,
    timeout: float,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """GET a public battle.training endpoint and return the JSON body.

    Raises:
        BattleTrainingAPIError: On a transport error, a non-2xx status, or a
            body that is not a JSON object.
    """
    url = f"{API_BASE_URL}{path}"
    try:
        with httpx.Client(timeout=timeout) as client:
            response = client.get(url, params=params, headers={"Accept": "application/json"})
    except httpx.TimeoutException as exc:
        msg = f"battle.training request timed out after {timeout:g} seconds."
        raise BattleTrainingAPIError(msg) from exc
    except httpx.RequestError as exc:
        msg = f"Could not reach the battle.training API: {type(exc).__name__}: {exc}"
        raise BattleTrainingAPIError(msg) from exc
    if not response.is_success:
        raise BattleTrainingAPIError(_error_message(response))
    try:
        body = response.json()
    except ValueError as exc:
        msg = "battle.training API returned a response that is not JSON."
        raise BattleTrainingAPIError(msg) from exc
    if not isinstance(body, dict):
        msg = "battle.training API returned an unexpected response shape."
        raise BattleTrainingAPIError(msg)
    return body


def bot_path(bot_name: str) -> str:
    """Return the API path for one bot, with the name safely quoted as one segment."""
    if bot_name in {".", ".."}:
        msg = "Enter a valid bot name."
        raise BattleTrainingAPIError(msg)
    return f"/api/bots/{quote(bot_name, safe='')}"
