"""The keyring: the one place that decides which secret keys encrypt, decrypt, sign, and verify.

The active ``SECRET_KEY`` encrypts. It is followed by the keys in
``SECRET_KEY_FALLBACKS``, which only decrypt and verify. HS256 tokens are signed
by ``TOKEN_SIGNING_KEY`` when it is set, and by the secret key otherwise. Keys are
named in logs and errors by key ID or by 1-based fallback position, never by value.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from typing import TYPE_CHECKING, Any

import jwt
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.fernet import Fernet, InvalidToken, MultiFernet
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
from langflow.services.secrets import formats

if TYPE_CHECKING:
    from collections.abc import Sequence

    from lfx.services.settings.service import SettingsService

_PEM_BLOCK = re.compile(r"-----BEGIN ([A-Z0-9 ]+)-----.*?-----END \1-----", re.DOTALL)
_MAX_LOGGED_KID_LENGTH = 64
SHORT_TOKEN_SIGNING_KEY_WARNING = (
    f"LANGFLOW_TOKEN_SIGNING_KEY is shorter than {MINIMUM_SECRET_KEY_LENGTH} characters. It still signs and "
    "verifies tokens, but a short key is easier to guess. Replace it with a longer key by following the "
    "token-signing key rotation steps."
)
_BLANK_TOKEN_SIGNING_KEY_WARNING = (
    "LANGFLOW_TOKEN_SIGNING_KEY is set but blank, so it is ignored and the secret key signs tokens."  # noqa: S105
)
_SHARED_TOKEN_SIGNING_KEY_WARNING = (
    "LANGFLOW_TOKEN_SIGNING_KEY is the same as LANGFLOW_SECRET_KEY, so token signing is not separated from "  # noqa: S105
    "encryption. Give LANGFLOW_TOKEN_SIGNING_KEY a key of its own by following the token-signing key steps."
)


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
    return formats.key_id(key)


def _fallbacks(settings_service: SettingsService) -> tuple[str, ...]:
    raw = getattr(settings_service.auth_settings, "SECRET_KEY_FALLBACKS", None)
    if raw is None:
        return ()
    return parse_secret_fallbacks(raw.get_secret_value())


def secret_keys(settings_service: SettingsService) -> tuple[str, ...]:
    """Return the active secret key first, then the fallbacks in order."""
    active = settings_service.auth_settings.SECRET_KEY.get_secret_value()
    return (active, *_fallbacks(settings_service))


def mode(settings_service: SettingsService) -> str:
    """Return ``SECRET_KEY_MODE``: ``"derived"`` or ``"legacy"``. Settings without it are ``"derived"``.

    The mode decides only what this process writes and signs, never what it reads or verifies.
    """
    return getattr(settings_service.auth_settings, "SECRET_KEY_MODE", "derived")


def _token_signing_key(settings_service: SettingsService) -> str:
    """Return ``TOKEN_SIGNING_KEY`` exactly as configured, or ``""`` when it is unset or blank."""
    raw = getattr(settings_service.auth_settings, "TOKEN_SIGNING_KEY", None)
    if raw is None:
        return ""
    value = raw.get_secret_value()
    # A blank value is not set, as a blank fallback entry is not listed.
    return value if value.strip() else ""


def is_token_signing_key_set(value: str, algorithm: object) -> bool:
    """Return True when a ``TOKEN_SIGNING_KEY`` value signs tokens under ``algorithm``.

    That is HS256 with a value that is not blank: a blank value counts as unset, and RS256 and
    RS512 ignore the setting. Code that reads the environment instead of settings uses this, so
    it agrees with the processes.
    """
    return algorithm in (None, "HS256") and bool(value.strip())


def has_token_signing_key(settings_service: SettingsService) -> bool:
    """Return True when ``TOKEN_SIGNING_KEY`` signs this process's tokens, so the secret key signs none."""
    return is_token_signing_key_set(
        _token_signing_key(settings_service), getattr(settings_service.auth_settings, "ALGORITHM", None)
    )


def _token_signing_fallbacks(settings_service: SettingsService) -> tuple[str, ...]:
    raw = getattr(settings_service.auth_settings, "TOKEN_SIGNING_KEY_FALLBACKS", None)
    if raw is None:
        return ()
    return parse_secret_fallbacks(raw.get_secret_value())


def token_signing_roots(settings_service: SettingsService) -> tuple[str, ...]:
    """Return the root keys for HS256 tokens. The first signs; every one verifies.

    The order is the token-signing key when it is set, otherwise the secret key; then the
    token-signing fallbacks; then the secret key fallbacks, only when no token-signing key
    is set. A key listed twice keeps its first place.
    """
    signing_key = _token_signing_key(settings_service)
    roots = [signing_key or settings_service.auth_settings.SECRET_KEY.get_secret_value()]
    roots.extend(_token_signing_fallbacks(settings_service))
    if not signing_key:
        roots.extend(_fallbacks(settings_service))
    return tuple(dict.fromkeys(roots))


class Encryptor:
    """Writes a stored value under the active key, as ``Fernet.encrypt`` does, and opens one as ``Decryptor`` does.

    In ``derived`` mode the value is an ``lf:v2:`` value. In ``legacy`` mode it is a
    Fernet token, as a released version writes. A fallback key never encrypts. Fernet's
    ``ttl`` keyword is not accepted, because the ``lf:v2:`` format records no timestamp.
    """

    def __init__(self, fernet: Fernet, root: str, write_mode: str, roots: tuple[str, ...] | None = None) -> None:
        self._fernet = fernet
        self._root = root
        self._write_mode = write_mode
        # Every root this keyring reads, active first. The Fernet keys for the fallbacks are built
        # only when a value is first decrypted, so building an Encryptor checks the active key alone.
        self._roots = roots if roots is not None else (root,)
        self._decryptor: Decryptor | None = None

    def encrypt(self, data: bytes) -> bytes:
        if self._write_mode == "legacy":
            return self._fernet.encrypt(data)
        return formats.encrypt_v2(data, self._root).encode()

    def decrypt(self, token: bytes | str) -> bytes:
        if self._decryptor is None:
            self._decryptor = _decryptor(self._roots, self._write_mode)
        return self._decryptor.decrypt(token)


def encryptor(settings_service: SettingsService) -> Encryptor:
    """Return an Encryptor that writes under the active key only, in the format the mode selects.

    Its ``decrypt`` opens what ``decryptor`` opens for the same settings. The active Fernet key
    is built here in both modes, so an unusable active key raises ``ValueError`` from this call.
    """
    roots = secret_keys(settings_service)
    active = roots[0]
    return Encryptor(Fernet(ensure_fernet_key(active)), active, mode(settings_service), roots)


class Decryptor:
    """Opens a stored value in either format, as ``Fernet.decrypt`` does. Every failure raises ``InvalidToken``.

    An ``lf:v2:`` value opens only with the root key its key ID names. Any other value
    is tried as a Fernet token under each key in keyring order. ``encrypt`` writes under the
    active key exactly as ``Encryptor.encrypt`` does. Fernet's ``ttl`` keyword is not accepted.
    """

    def __init__(self, fernet: MultiFernet, roots: tuple[str, ...], active_encryptor: Encryptor) -> None:
        self._fernet = fernet
        self._roots = roots
        self._encryptor = active_encryptor

    def encrypt(self, data: bytes) -> bytes:
        return self._encryptor.encrypt(data)

    def decrypt(self, token: bytes | str) -> bytes:
        try:
            text = token.decode() if isinstance(token, bytes) else token
        except UnicodeDecodeError:
            raise InvalidToken from None
        # A value in either format is ASCII. Fernet would raise ValueError for other text.
        if isinstance(text, str) and not text.isascii():
            raise InvalidToken
        # Anything that is neither str nor bytes goes to Fernet, which raises TypeError as before.
        if isinstance(text, str) and text.startswith(formats.V2_PREFIX):
            try:
                plaintext, _ = formats.decrypt_v2(text, self._roots)
            except formats.UnknownKeyIdError as exc:
                logger.warning("Stored value names key ID %s, which is not in the keyring", exc.key_id)
                raise
            return plaintext
        return self._fernet.decrypt(token)


def _decryptor(roots: tuple[str, ...], write_mode: str) -> Decryptor:
    fernets: list[Fernet] = []
    for key in roots:
        fernets.append(Fernet(ensure_fernet_key(key)))
        if len(key) < MINIMUM_SECRET_KEY_LENGTH:
            fernets.append(Fernet(_ensure_legacy_fernet_key(key)))
    # The first Fernet is the active key's own, never its pre-1.10.1 legacy key, so it writes as Encryptor does.
    active_encryptor = Encryptor(fernets[0], roots[0], write_mode, roots)
    return Decryptor(MultiFernet(fernets), roots, active_encryptor)


def decryptor(settings_service: SettingsService) -> Decryptor:
    """Return a Decryptor that opens values written under the active key or any fallback.

    For Fernet values, each key shorter than the minimum length is followed by its
    pre-1.10.1 legacy key. The Fernet keys are built here, so an unusable key raises
    ``ValueError`` from this call. Its ``encrypt`` writes as ``encryptor`` does for the same settings.
    """
    return _decryptor(secret_keys(settings_service), mode(settings_service))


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
    """Sign with the active key and the configured algorithm.

    RS256 and RS512 sign with the private key and set ``kid`` to the public key's ID, in
    either mode. HS256 in ``derived`` mode signs with the token-signing key derived from the
    first token-signing root, and sets ``kid`` to that root's ID. HS256 in ``legacy`` mode
    signs with the secret key itself and sets no ``kid``, as a released version does.
    """
    algorithm = settings_service.auth_settings.ALGORITHM
    if algorithm.is_asymmetric():
        signing_key = get_jwt_signing_key(settings_service)
        kid = rsa_key_id(get_jwt_verification_key(settings_service))
        return jwt.encode(payload, signing_key, algorithm=algorithm, headers={"kid": kid})
    if mode(settings_service) == "legacy":
        return jwt.encode(payload, get_jwt_signing_key(settings_service), algorithm=algorithm)
    root = token_signing_roots(settings_service)[0]
    derived_key = formats.derive_key(root, formats.PURPOSE_TOKEN_SIGNING)
    return jwt.encode(payload, derived_key, algorithm=algorithm, headers={"kid": secret_key_id(root)})


def _verification_keys(settings_service: SettingsService) -> tuple[str, ...]:
    """Return the active verification key first, then the fallbacks that apply to the algorithm.

    For HS256 these are the token-signing roots.
    """
    active = get_jwt_verification_key(settings_service)  # raises JWTKeyError when the active key is missing
    if settings_service.auth_settings.ALGORITHM.is_asymmetric():
        return (active, *public_key_fallbacks(settings_service))
    return token_signing_roots(settings_service)


def _verification_key_id(settings_service: SettingsService, key: str) -> str | None:
    if settings_service.auth_settings.ALGORITHM.is_asymmetric():
        try:
            return rsa_key_id(key)
        except ValueError:
            return None
    return secret_key_id(key)


def verify_jwt(settings_service: SettingsService, token: str, **decode_options: Any) -> dict[str, Any]:
    """Verify a Langflow token against the active key, then the fallbacks.

    For HS256, a token with a ``kid`` verifies only with the token-signing key derived from
    the root that has that ID. A token with no ``kid`` is tried against each root itself,
    never a derived key, and never against the active ``TOKEN_SIGNING_KEY``: only a released
    version or a ``legacy`` process signs with no ``kid``, and both sign with the secret key.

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

    def decode(key: str | bytes) -> dict[str, Any]:
        return jwt.decode(token, key, algorithms=[algorithm], **decode_options)  # step 6

    if "kid" in header:  # step 4: verify only with the key that has this ID
        for key in keys:
            if _verification_key_id(settings_service, key) == header["kid"]:
                if algorithm.is_asymmetric():
                    return decode(key)
                # An HS256 kid names a root. The token is signed with that root's derived key.
                return decode(formats.derive_key(key, formats.PURPOSE_TOKEN_SIGNING))
        logger.debug("Token kid %r matches no Langflow key", header["kid"][:_MAX_LOGGED_KID_LENGTH])
        msg = "Signature verification failed"
        raise jwt.InvalidSignatureError(msg)

    # step 5: no kid, so a released version or a legacy-mode process signed it. Try each key
    # itself in order; for HS256 that is each root, never a derived key. Both sign with the secret
    # key, so the active token-signing key, which neither knows, is skipped. Its fallbacks still apply.
    if has_token_signing_key(settings_service):
        keys = keys[1:]
    for key in keys:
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
    """Raise KeyringError when a fallback is unusable or equals its active key, or the mode refuses a setting."""
    _validate_public_key_fallbacks(settings_service)
    active = settings_service.auth_settings.SECRET_KEY.get_secret_value()
    try:
        Fernet(ensure_fernet_key(active))
    except ValueError:
        msg = "LANGFLOW_SECRET_KEY is unusable. Supply a URL-safe base64-encoded 32-byte key."
        raise KeyringError(msg, setting="LANGFLOW_SECRET_KEY") from None
    check_secret_fallbacks(active, _fallbacks(settings_service))
    _validate_token_signing_keys(settings_service)


def _validate_token_signing_keys(settings_service: SettingsService) -> None:
    algorithm = getattr(settings_service.auth_settings, "ALGORITHM", None)
    signing_key = _token_signing_key(settings_service)
    signing_fallbacks = _token_signing_fallbacks(settings_service)
    if algorithm is not None and algorithm.is_asymmetric():
        if signing_key or signing_fallbacks:
            logger.warning(
                "LANGFLOW_TOKEN_SIGNING_KEY and LANGFLOW_TOKEN_SIGNING_KEY_FALLBACKS apply to HS256 only, "
                "and the algorithm is %s. Both are ignored.",
                algorithm,
            )
        return
    if signing_key and mode(settings_service) == "legacy":
        msg = (
            "LANGFLOW_SECRET_KEY_MODE is legacy and LANGFLOW_TOKEN_SIGNING_KEY is set. A released version "
            "cannot verify tokens signed by a token-signing key, so the two cannot be combined. Remove "
            "LANGFLOW_TOKEN_SIGNING_KEY, or set LANGFLOW_SECRET_KEY_MODE to derived."
        )
        raise KeyringError(msg, setting="LANGFLOW_SECRET_KEY_MODE")
    active_setting = "LANGFLOW_TOKEN_SIGNING_KEY" if signing_key else "LANGFLOW_SECRET_KEY"
    active = token_signing_roots(settings_service)[0]
    for position, key in enumerate(signing_fallbacks, start=1):
        if key == active:
            msg = f"LANGFLOW_TOKEN_SIGNING_KEY_FALLBACKS entry (fallback {position}) is the same as {active_setting}."
            raise KeyringError(msg, setting="LANGFLOW_TOKEN_SIGNING_KEY_FALLBACKS")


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
    """Validate the keys, then log the mode and key IDs, and warn about short or whitespace-padded keys."""
    validate(settings_service)
    active, *fallbacks = secret_keys(settings_service)
    fallback_ids = ", ".join(secret_key_id(key) for key in fallbacks) or "none"
    auth_settings = settings_service.auth_settings
    algorithm = getattr(auth_settings, "ALGORITHM", None)
    token_roots: tuple[str, ...] = ()
    if algorithm is not None and algorithm.is_asymmetric():
        public_fallback_ids = ", ".join(rsa_key_id(pem) for pem in public_key_fallbacks(settings_service)) or "none"
        logger.info(
            "Secret keyring: mode %s; active key ID %s; fallback key IDs: %s; "
            "RSA signing active key ID %s; RSA public fallback key IDs: %s",
            mode(settings_service),
            secret_key_id(active),
            fallback_ids,
            rsa_key_id(auth_settings.PUBLIC_KEY) if auth_settings.PUBLIC_KEY else "none",
            public_fallback_ids,
        )
    else:
        token_roots = token_signing_roots(settings_service)
        signing_root, *signing_fallbacks = token_roots
        logger.info(
            "Secret keyring: mode %s; active key ID %s; fallback key IDs: %s; "
            "token-signing active key ID %s; token-signing fallback key IDs: %s",
            mode(settings_service),
            secret_key_id(active),
            fallback_ids,
            secret_key_id(signing_root),
            ", ".join(secret_key_id(key) for key in signing_fallbacks) or "none",
        )
        signing_key = _token_signing_key(settings_service)
        if signing_key and len(signing_key) < MINIMUM_SECRET_KEY_LENGTH:
            logger.warning(SHORT_TOKEN_SIGNING_KEY_WARNING)
        if signing_key and signing_key == active:
            logger.warning(_SHARED_TOKEN_SIGNING_KEY_WARNING)
        configured = getattr(auth_settings, "TOKEN_SIGNING_KEY", None)
        if configured is not None and configured.get_secret_value() and not signing_key:
            # Non-empty but blank: treated as unset, which the operator may not expect.
            logger.warning(_BLANK_TOKEN_SIGNING_KEY_WARNING)
    for key in (active, *fallbacks):
        if key != key.strip():
            logger.warning(
                "Secret key %s has leading or trailing whitespace. It is used exactly as written, so every "
                "replica must carry the same whitespace.",
                secret_key_id(key),
            )
    for key in token_roots:
        # A secret key listed as a token-signing root was warned about above.
        if key not in (active, *fallbacks) and key != key.strip():
            logger.warning(
                "Token-signing key %s has leading or trailing whitespace. It is used exactly as written, so "
                "every replica must carry the same whitespace.",
                secret_key_id(key),
            )
