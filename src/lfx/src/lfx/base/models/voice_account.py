"""Which voice and action models an account can use now, so that a retired one is replaced by itself."""

from __future__ import annotations

import hashlib
import re
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

import httpx

from lfx.base.models.voice_constants import VOICE_MODELS_DETAILED, is_voice_row, voice_row
from lfx.base.models.voice_provider import resolve_voice_endpoint
from lfx.log.logger import logger

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from uuid import UUID

# The model behind OpenAI's Skydive. It decides the actions; the voice model holds the conversation.
DEFAULT_ACTION_MODEL = "gpt-6.1-terra"

AccountModels = dict[str, str | None]
"""Model names, each with the day the provider turns it off, or None when no day is set."""

_VOICE_NAME = re.compile(r"gpt-live-(\d+(?:\.\d+)*)")
_ACTION_NAME = re.compile(r"gpt-(\d+(?:\.\d+)*)-(terra|sol|luna|astra)")
# The order in which one family stands in for another that is gone.
_ACTION_FAMILIES = ("terra", "sol", "luna", "astra")

_LIST_TIMEOUT_S = 5.0
_KEEP_S = 600.0
_KEEP_FAILURE_S = 30.0
_MAX_ACCOUNTS = 256
_listed: dict[str, tuple[float, AccountModels | None]] = {}


def _version(match: re.Match[str]) -> tuple[int, ...]:
    return tuple(int(part) for part in match.group(1).split("."))


def _voice_version(name: str) -> tuple[int, ...] | None:
    match = _VOICE_NAME.fullmatch(name)
    return _version(match) if match else None


# Older voice models were never tried with the session this Langflow opens.
_OLDEST_VOICE = min(version for row in VOICE_MODELS_DETAILED if (version := _voice_version(row["name"])))


def is_voice_model(name: str) -> bool:
    version = _voice_version(name)
    return version is not None and version >= _OLDEST_VOICE


def is_hosted_action_model(name: str) -> bool:
    """Whether the voice provider can run this model itself, inside the voice session."""
    return _ACTION_NAME.fullmatch(name) is not None


def is_action_model_edition(name: str) -> bool:
    """A special edition of such a model, for example for one industry. It is not meant for general work."""
    match = _ACTION_NAME.match(name)
    return match is not None and match.end() < len(name)


def newest_voice_first(names: Iterable[str]) -> list[str]:
    return sorted(filter(is_voice_model, set(names)), key=lambda name: _voice_version(name) or (), reverse=True)


def _is_on(shutdown_date: Any) -> bool:
    return not isinstance(shutdown_date, str) or shutdown_date > datetime.now(timezone.utc).date().isoformat()


def _fetch(variables: dict[str, str]) -> AccountModels | None:
    try:
        endpoint = resolve_voice_endpoint(variables)
        options: dict[str, Any] = {**endpoint.client_kwargs, "timeout": _LIST_TIMEOUT_S}
        with httpx.Client(**options) as client:
            response = client.get(f"{endpoint.base_url}/models", headers=endpoint.headers)
        response.raise_for_status()
        rows = [row for row in response.json()["data"] if isinstance(row.get("id"), str)]
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as exc:
        logger.debug("Could not list the account's voice models: %s", type(exc).__name__)
        return None
    known = [row for row in rows if _VOICE_NAME.fullmatch(row["id"]) or _ACTION_NAME.fullmatch(row["id"])]
    return {row["id"]: row.get("shutdown_date") for row in known if _is_on(row.get("shutdown_date"))}


def list_account_models(variables: dict[str, str]) -> AccountModels | None:
    """The voice and action models the key can use, or None when the provider does not say."""
    identity = "\0".join(str(variables.get(name) or "") for name in ("OPENAI_API_KEY", "OPENAI_BASE_URL"))
    key = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    now = time.monotonic()
    kept = _listed.get(key)
    if kept and kept[0] > now:
        return kept[1]
    models = _fetch(variables)
    if len(_listed) >= _MAX_ACCOUNTS:
        _listed.clear()
    _listed[key] = (now + (_KEEP_FAILURE_S if models is None else _KEEP_S), models)
    return models


def usable_voice_model(account: AccountModels | None, chosen: str, allowed: Callable[[str], bool]) -> str:
    """The chosen voice model, or the newest one the account still has once the chosen one is gone."""
    if account is None or chosen in account:
        return chosen
    return next(filter(allowed, newest_voice_first(account)), chosen)


def action_model_options(account: AccountModels | None, allowed: Callable[[str], bool]) -> list[str]:
    """The newest action model of each family, which keeps the choice short."""
    newest: dict[str, tuple[tuple[int, ...], str]] = {}
    for name in account or {}:
        match = _ACTION_NAME.fullmatch(name)
        if match and allowed(name):
            newest[match.group(2)] = max(newest.get(match.group(2), ((), "")), (_version(match), name))
    return [newest[family][1] for family in _ACTION_FAMILIES if family in newest]


def usable_action_model(account: AccountModels | None, chosen: str, allowed: Callable[[str], bool]) -> str | None:
    """The chosen action model, or the closest one still there. None when policy allows none."""
    if allowed(chosen) and (account is None or chosen in account):
        return chosen
    options = action_model_options(account, allowed)
    match = _ACTION_NAME.fullmatch(chosen)
    family = match.group(2) if match else None
    same = [name for name in options if name.endswith(f"-{family}")]
    return next(iter(same or options), None) or (chosen if allowed(chosen) else None)


def add_account_voice_models(provider_models: list[dict], user_id: UUID | str | None, enabled: Iterable[str]) -> None:
    """List the account's voice models next to the ones Langflow ships, where the catalog shows voice models."""
    for entry in provider_models:
        rows = entry.get("models", [])
        shipped = {row.get("model_name") for row in rows if is_voice_row(row)}
        if not user_id or not shipped or entry.get("provider") not in enabled:
            continue
        from lfx.base.models.unified_models import get_all_variables_for_provider

        account = list_account_models(get_all_variables_for_provider(user_id, entry["provider"]))
        for name in newest_voice_first(account or {}):
            if name not in shipped:
                row = voice_row(name)
                rows.append(
                    {
                        "model_name": name,
                        "metadata": {key: row[key] for key in row if key not in {"provider", "name"}},
                    }
                )
        entry["num_models"] = len(rows)
