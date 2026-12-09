"""The keyring: the one place that decides which secret keys encrypt, decrypt, and verify.

The active ``SECRET_KEY`` encrypts. It is followed by the keys in
``SECRET_KEY_FALLBACKS``, which only decrypt and verify. Keys are named in logs
and errors by key ID or by 1-based fallback position, never by value.
"""

from __future__ import annotations

import hashlib
import hmac
from typing import TYPE_CHECKING

from cryptography.fernet import Fernet, MultiFernet
from lfx.log.logger import logger
from lfx.services.settings.constants import MINIMUM_SECRET_KEY_LENGTH

from langflow.services.auth.utils import _ensure_legacy_fernet_key, ensure_fernet_key

if TYPE_CHECKING:
    from lfx.services.settings.service import SettingsService

_KEY_ID_CONTEXT = b"langflow/keyring/key-id/v1"
_KEY_ID_LENGTH = 16


class KeyringError(ValueError):
    """The configured keys are unusable. Messages never contain key material."""


def parse_secret_fallbacks(raw: str) -> tuple[str, ...]:
    """Split a comma-separated list, dropping blank entries and keeping the rest verbatim."""
    return tuple(entry for entry in raw.split(",") if entry.strip())


def secret_key_id(key: str) -> str:
    """Return the non-secret ID of a secret key."""
    return hmac.new(_KEY_ID_CONTEXT, key.encode(), hashlib.sha256).hexdigest()[:_KEY_ID_LENGTH]


def _fallbacks(settings_service: SettingsService) -> tuple[str, ...]:
    raw = getattr(settings_service.auth_settings, "SECRET_KEY_FALLBACKS", None)
    if raw is None:
        return ()
    return parse_secret_fallbacks(raw.get_secret_value())


def secret_keys(settings_service: SettingsService) -> tuple[str, ...]:
    """Return the active secret key first, then the fallbacks in order."""
    active = settings_service.auth_settings.SECRET_KEY.get_secret_value()
    return (active, *_fallbacks(settings_service))


def encryptor(settings_service: SettingsService) -> Fernet:
    """Return a Fernet for the active key only."""
    return Fernet(ensure_fernet_key(settings_service.auth_settings.SECRET_KEY.get_secret_value()))


def decryptor(settings_service: SettingsService) -> MultiFernet:
    """Return a MultiFernet that opens values written under the active key or any fallback.

    Each key shorter than the minimum length is followed by its pre-1.10.1 legacy key.
    """
    fernets: list[Fernet] = []
    for key in secret_keys(settings_service):
        fernets.append(Fernet(ensure_fernet_key(key)))
        if len(key) < MINIMUM_SECRET_KEY_LENGTH:
            fernets.append(Fernet(_ensure_legacy_fernet_key(key)))
    return MultiFernet(fernets)


def validate(settings_service: SettingsService) -> None:
    """Raise KeyringError when a fallback is unusable or equals the active key."""
    active = settings_service.auth_settings.SECRET_KEY.get_secret_value()
    for position, key in enumerate(_fallbacks(settings_service), start=1):
        if key == active:
            msg = f"LANGFLOW_SECRET_KEY_FALLBACKS entry (fallback {position}) is the same as LANGFLOW_SECRET_KEY."
            raise KeyringError(msg)
        try:
            Fernet(ensure_fernet_key(key))
        except ValueError as exc:
            msg = (
                f"LANGFLOW_SECRET_KEY_FALLBACKS entry (fallback {position}) is not a usable key: "
                "it must be a URL-safe base64-encoded 32-byte key."
            )
            raise KeyringError(msg) from exc


def check_and_log(settings_service: SettingsService) -> None:
    """Validate the keys, then log their IDs and warn about keys with surrounding whitespace."""
    validate(settings_service)
    active, *fallbacks = secret_keys(settings_service)
    fallback_ids = ", ".join(secret_key_id(key) for key in fallbacks) or "none"
    logger.info("Secret keyring: active key ID %s; fallback key IDs: %s", secret_key_id(active), fallback_ids)
    for key in (active, *fallbacks):
        if key != key.strip():
            logger.warning(
                "Secret key %s has leading or trailing whitespace. It is used exactly as written, so every "
                "replica must carry the same whitespace.",
                secret_key_id(key),
            )
