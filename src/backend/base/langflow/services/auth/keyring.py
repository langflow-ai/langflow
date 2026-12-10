"""The keyring: the one place that decides which secret keys encrypt, decrypt, and verify.

The active ``SECRET_KEY`` encrypts. It is followed by the keys in
``SECRET_KEY_FALLBACKS``, which only decrypt and verify. Keys are named in logs
and errors by key ID or by 1-based fallback position, never by value.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
from typing import TYPE_CHECKING, Any

import jwt
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.fernet import Fernet, MultiFernet
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key
from jwt.algorithms import RSAAlgorithm
from lfx.log.logger import logger
from lfx.services.settings.constants import MINIMUM_SECRET_KEY_LENGTH

from langflow.services.auth.utils import (
    _ensure_legacy_fernet_key,
    ensure_fernet_key,
    get_jwt_signing_key,
    get_jwt_verification_key,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from lfx.services.settings.service import SettingsService

_KEY_ID_CONTEXT = b"langflow/keyring/key-id/v1"
_KEY_ID_LENGTH = 16
_PEM_BLOCK = re.compile(r"-----BEGIN ([A-Z0-9 ]+)-----.*?-----END \1-----", re.DOTALL)
_MAX_LOGGED_KID_LENGTH = 64


class KeyringError(ValueError):
    """The configured keys are unusable. Messages never contain key material.

    ``setting`` names the environment variable at fault, when it is known.
    """

    def __init__(self, message: str, *, setting: str | None = None) -> None:
        super().__init__(message)
        self.setting = setting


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


def public_key_fallbacks(settings_service: SettingsService) -> tuple[str, ...]:
    """Return each PEM block in ``PUBLIC_KEY_FALLBACKS``. Text outside a block is ignored."""
    raw = getattr(settings_service.auth_settings, "PUBLIC_KEY_FALLBACKS", "") or ""
    return tuple(match.group(0) for match in _PEM_BLOCK.finditer(raw))


def _load_rsa_public_key(public_key_pem: str) -> RSAPublicKey:
    try:
        key = load_pem_public_key(public_key_pem.encode())
    except (ValueError, UnsupportedAlgorithm) as exc:
        msg = "not a PEM public key"
        raise ValueError(msg) from exc
    if not isinstance(key, RSAPublicKey):
        msg = "not an RSA public key"
        raise ValueError(msg)  # noqa: TRY004
    return key


def rsa_key_id(public_key_pem: str) -> str:
    """Return the RFC 7638 JWK thumbprint (SHA-256, base64url, no padding) of an RSA public key."""
    jwk = RSAAlgorithm.to_jwk(_load_rsa_public_key(public_key_pem), as_dict=True)
    canonical = json.dumps({"e": jwk["e"], "kty": jwk["kty"], "n": jwk["n"]}, separators=(",", ":"))
    return base64.urlsafe_b64encode(hashlib.sha256(canonical.encode()).digest()).rstrip(b"=").decode()


def sign_jwt(settings_service: SettingsService, payload: dict[str, Any]) -> str:
    """Sign with the active key and the configured algorithm, and set ``kid`` to the active key's ID."""
    algorithm = settings_service.auth_settings.ALGORITHM
    signing_key = get_jwt_signing_key(settings_service)
    if algorithm.is_asymmetric():
        kid = rsa_key_id(get_jwt_verification_key(settings_service))
    else:
        kid = secret_key_id(signing_key)
    return jwt.encode(payload, signing_key, algorithm=algorithm, headers={"kid": kid})


def _verification_keys(settings_service: SettingsService) -> tuple[str, ...]:
    """Return the active verification key first, then the fallbacks that apply to the algorithm."""
    active = get_jwt_verification_key(settings_service)  # raises JWTKeyError when the active key is missing
    if settings_service.auth_settings.ALGORITHM.is_asymmetric():
        return (active, *public_key_fallbacks(settings_service))
    return (active, *_fallbacks(settings_service))


def _verification_key_id(settings_service: SettingsService, key: str) -> str | None:
    if settings_service.auth_settings.ALGORITHM.is_asymmetric():
        try:
            return rsa_key_id(key)
        except ValueError:
            return None
    return secret_key_id(key)


def verify_jwt(settings_service: SettingsService, token: str, **decode_options: Any) -> dict[str, Any]:
    """Verify a Langflow token against the active key, then the fallbacks.

    Raises only PyJWT exceptions, apart from ``JWTKeyError`` when the active key is not configured.
    """
    algorithm = settings_service.auth_settings.ALGORITHM
    keys = _verification_keys(settings_service)  # step 1: active key first, then fallbacks
    try:
        header = jwt.get_unverified_header(token)  # step 2: DecodeError on a malformed header
    except jwt.DecodeError:
        raise
    except jwt.InvalidTokenError as exc:
        # Newer PyJWT rejects a non-string kid while reading the header. Report it as step 3 does.
        raise jwt.DecodeError(str(exc)) from exc
    if "kid" in header and not isinstance(header["kid"], str):  # step 3
        msg = "Invalid token header: kid must be a string"
        raise jwt.DecodeError(msg)

    def decode(key: str) -> dict[str, Any]:
        return jwt.decode(token, key, algorithms=[algorithm], **decode_options)  # step 6

    if "kid" in header:  # step 4: verify only with the key that has this ID
        for key in keys:
            if _verification_key_id(settings_service, key) == header["kid"]:
                return decode(key)
        logger.debug("Token kid %r matches no Langflow key", header["kid"][:_MAX_LOGGED_KID_LENGTH])
        msg = "Signature verification failed"
        raise jwt.InvalidSignatureError(msg)

    for key in keys:  # step 5: no kid, so the token predates key IDs; try each key in order
        try:
            return decode(key)
        except jwt.InvalidSignatureError:
            continue
    msg = "Signature verification failed"
    raise jwt.InvalidSignatureError(msg)


def check_secret_fallbacks(active: str, fallbacks: Sequence[str]) -> None:
    """Raise KeyringError when a fallback is unusable or equals the active key.

    Fallbacks are named by 1-based position, never by value.
    """
    for position, key in enumerate(fallbacks, start=1):
        if key == active:
            msg = f"LANGFLOW_SECRET_KEY_FALLBACKS entry (fallback {position}) is the same as LANGFLOW_SECRET_KEY."
            raise KeyringError(msg, setting="LANGFLOW_SECRET_KEY_FALLBACKS")
        try:
            Fernet(ensure_fernet_key(key))
        except ValueError as exc:
            msg = (
                f"LANGFLOW_SECRET_KEY_FALLBACKS entry (fallback {position}) is not a usable key: "
                "it must be a URL-safe base64-encoded 32-byte key."
            )
            raise KeyringError(msg, setting="LANGFLOW_SECRET_KEY_FALLBACKS") from exc


def validate(settings_service: SettingsService) -> None:
    """Raise KeyringError when a fallback is unusable or equals the active key."""
    _validate_public_key_fallbacks(settings_service)
    check_secret_fallbacks(settings_service.auth_settings.SECRET_KEY.get_secret_value(), _fallbacks(settings_service))


def _validate_public_key_fallbacks(settings_service: SettingsService) -> None:
    auth_settings = settings_service.auth_settings
    raw = getattr(auth_settings, "PUBLIC_KEY_FALLBACKS", "") or ""
    algorithm = getattr(auth_settings, "ALGORITHM", None)
    if algorithm is None or not algorithm.is_asymmetric():
        if raw.strip():
            logger.warning(
                "LANGFLOW_PUBLIC_KEY_FALLBACKS is set but the algorithm is %s. It is ignored.",
                algorithm,
            )
        return
    if _PEM_BLOCK.sub("", raw).strip():
        msg = (
            "LANGFLOW_PUBLIC_KEY_FALLBACKS contains text outside complete PEM public key blocks "
            "(for example a file path, a truncated key, or mismatched BEGIN and END lines). "
            "Set it to concatenated PEM public keys only."
        )
        raise KeyringError(msg, setting="LANGFLOW_PUBLIC_KEY_FALLBACKS")
    active_id = rsa_key_id(auth_settings.PUBLIC_KEY) if auth_settings.PUBLIC_KEY else None
    for position, pem in enumerate(public_key_fallbacks(settings_service), start=1):
        try:
            fallback_id = rsa_key_id(pem)
        except ValueError as exc:
            msg = (
                f"LANGFLOW_PUBLIC_KEY_FALLBACKS entry (fallback {position}) is not a usable key: "
                "it must be a PEM-encoded RSA public key."
            )
            raise KeyringError(msg, setting="LANGFLOW_PUBLIC_KEY_FALLBACKS") from exc
        if fallback_id == active_id:
            msg = f"LANGFLOW_PUBLIC_KEY_FALLBACKS entry (fallback {position}) is the same as the active public key."
            raise KeyringError(msg, setting="LANGFLOW_PUBLIC_KEY_FALLBACKS")


def check_and_log(settings_service: SettingsService) -> None:
    """Validate the keys, then log their IDs and warn about keys with surrounding whitespace."""
    validate(settings_service)
    active, *fallbacks = secret_keys(settings_service)
    fallback_ids = ", ".join(secret_key_id(key) for key in fallbacks) or "none"
    auth_settings = settings_service.auth_settings
    algorithm = getattr(auth_settings, "ALGORITHM", None)
    if algorithm is not None and algorithm.is_asymmetric():
        public_fallback_ids = ", ".join(rsa_key_id(pem) for pem in public_key_fallbacks(settings_service)) or "none"
        logger.info(
            "Secret keyring: active key ID %s; fallback key IDs: %s; "
            "RSA signing active key ID %s; RSA public fallback key IDs: %s",
            secret_key_id(active),
            fallback_ids,
            rsa_key_id(auth_settings.PUBLIC_KEY) if auth_settings.PUBLIC_KEY else "none",
            public_fallback_ids,
        )
    else:
        logger.info("Secret keyring: active key ID %s; fallback key IDs: %s", secret_key_id(active), fallback_ids)
    for key in (active, *fallbacks):
        if key != key.strip():
            logger.warning(
                "Secret key %s has leading or trailing whitespace. It is used exactly as written, so every "
                "replica must carry the same whitespace.",
                secret_key_id(key),
            )
