"""Explicit-key cryptography extracted from the offline key migration script.

These helpers use only the keys supplied by the caller. The runtime auth
service may have different keys from the operator running the audit.
"""

import base64
import binascii
import hashlib
import hmac
import json
import os
import random
from collections.abc import Sequence

from cryptography.exceptions import InvalidTag
from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from langflow.services.auth.mcp_encryption import MCP_SECRET_CONFIG_MAPS, _argv_secret_positions

# The names marked F401 are unused here. Callers such as scripts/migrate_secret_key.py import them from here.
from langflow.services.secrets.formats import (
    AES_256_GCM,
    FERNET,
    FERNET_MIN_TOKEN_BYTES,  # noqa: F401
    FERNET_VERSION_BYTE,  # noqa: F401
    V2_PREFIX,
    decrypt_v2,
    encrypt_v2,
    looks_like_ciphertext,
    looks_like_fernet_token,  # noqa: F401
)

# The formats encrypt_with_key writes. SSO client secrets keep their own envelope.
ENCRYPTION_FORMATS = (AES_256_GCM, FERNET)
MINIMUM_KEY_LENGTH = 32
# Holds the new key from just before the database commit until it replaces secret_key.
PENDING_KEY_FILENAME = "secret_key.new"
# Columns that hold a single Fernet token: (table, primary key, column, description).
FERNET_TOKEN_COLUMNS = [
    # Authentication uses apikey.api_key_hash, but the stored value is lost if not rotated.
    ("apikey", "id", "api_key", "stored API key values"),
    ("deployment_provider_account", "id", "api_key", "deployment provider API keys"),
    ("connection_secret", "connection_id", "encrypted_payload", "connection credentials"),
    ("trigger", "id", "signing_secret_encrypted", "trigger signing secrets"),
]
SENSITIVE_AUTH_FIELDS = ["oauth_client_secret", "api_key"]
# Must match langflow.services.variable.constants.CREDENTIAL_TYPE
CREDENTIAL_TYPE = "Credential"
SSO_ENVELOPE_HEADER = "lf-sso:v1:hkdf-sha256-v1:aes-256-gcm"
SSO_AAD = SSO_ENVELOPE_HEADER.encode()
SSO_HKDF_SALT = b"langflow/sso/client-secret/hkdf-salt/v1"
SSO_HKDF_INFO = b"langflow/sso/client-secret/encryption"
SSO_NONCE_BYTES = 12
SSO_TAG_BYTES = 16
SSO_ENVELOPE_PARTS = 6
SSO_HEADER_PARTS = 4
SSO_BASE64URL_ALPHABET = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")
RECEIPT_FINGERPRINT_CONTEXT = b"langflow/secret-rotation/root-fingerprint/v1"


def receipt_fingerprint(key: str) -> str:
    """Identify a root without exposing the Fernet key derived from short roots."""
    return hmac.new(RECEIPT_FINGERPRINT_CONTEXT, key.encode(), hashlib.sha256).hexdigest()


def key_fingerprint(key: str) -> str:
    """Identify a key without revealing it: the first 12 hex characters of its SHA-256."""
    return hashlib.sha256(key.encode()).hexdigest()[:12]


def ensure_valid_key(s: str) -> bytes:
    """Convert a secret key string to the Fernet key the app encrypts with.

    For keys shorter than MINIMUM_KEY_LENGTH (32), the key is the SHA-256 digest
    of the secret, as the app has done since 1.10.1. For longer keys, pads with
    '=' to ensure valid base64 encoding.

    NOTE: This mirrors langflow.services.auth.utils.ensure_fernet_key.
    Keep in sync if encryption logic changes.
    """
    if len(s) < MINIMUM_KEY_LENGTH:
        return base64.urlsafe_b64encode(hashlib.sha256(s.encode()).digest())
    padding_needed = -len(s) % 4
    return (s + "=" * padding_needed).encode()


def legacy_short_key(s: str) -> bytes:
    """The pre-1.10.1 key for a short secret, used only to read values written back then.

    Mirrors langflow.services.auth.utils._ensure_legacy_fernet_key.
    """
    legacy_random = random.Random(s)  # noqa: S311 - reproduces a historical derivation, never encrypts
    return base64.urlsafe_b64encode(bytes(legacy_random.getrandbits(8) for _ in range(32)))


def _is_v2(encrypted: object) -> bool:
    return isinstance(encrypted, str) and encrypted.startswith(V2_PREFIX)


def _decrypt_v2(encrypted: str, keys: Sequence[str]) -> tuple[str, int]:
    plaintext, index = decrypt_v2(encrypted, keys)
    return plaintext.decode(), index


def decrypt_with_key(encrypted: str, key: str) -> str:
    """Decrypt a value in either format with the given key.

    An ``lf:v2:`` value opens only when it names this key. A Fernet token of a short
    key also opens with that key's pre-1.10.1 derivation, which never applies to ``lf:v2:``.
    """
    if _is_v2(encrypted):
        return _decrypt_v2(encrypted, (key,))[0]
    fernet = Fernet(ensure_valid_key(key))
    if len(key) < MINIMUM_KEY_LENGTH:
        fernet = MultiFernet([fernet, Fernet(legacy_short_key(key))])
    return fernet.decrypt(encrypted.encode()).decode()


def decrypt_with_keys(encrypted: str, keys: Sequence[str]) -> tuple[str, int]:
    """Decrypt a value in either format; return the plaintext and the index of the key that opened it.

    An ``lf:v2:`` value is opened only with the key its key ID names. When no key has
    that ID, ``UnknownKeyIdError`` (an ``InvalidToken``) says which ID it names. A
    Fernet token is tried under each key in order. Raises ``InvalidToken`` when no key
    opens a value, including a key that cannot build a Fernet.
    """
    if _is_v2(encrypted):
        return _decrypt_v2(encrypted, keys)
    for index, key in enumerate(keys):
        try:
            return decrypt_with_key(encrypted, key), index
        except (InvalidToken, ValueError):
            continue
    raise InvalidToken


def encrypt_with_key(plaintext: str, key: str, encryption_format: str = AES_256_GCM) -> str:
    """Encrypt data with the given key, as an ``lf:v2:`` value by default or as a Fernet token.

    Raises ValueError for any format but ``aes-256-gcm`` and ``fernet``.
    """
    if encryption_format == AES_256_GCM:
        return encrypt_v2(plaintext.encode(), key)
    if encryption_format == FERNET:
        return Fernet(ensure_valid_key(key)).encrypt(plaintext.encode()).decode()
    msg = f"The encryption format must be {' or '.join(ENCRYPTION_FORMATS)}."
    raise ValueError(msg)


def migrate_value(encrypted: str, old_key: str, new_key: str) -> str | None:
    """Decrypt with old key and re-encrypt with new key, in the format the value is in.

    Returns:
        The re-encrypted value, or None if decryption fails (invalid key or corrupted data).
    """
    try:
        plaintext = decrypt_with_key(encrypted, old_key)
        return encrypt_with_key(plaintext, new_key, AES_256_GCM if _is_v2(encrypted) else FERNET)
    # ValueError: the old key cannot build a Fernet, so no Fernet token can be under it.
    except (InvalidToken, ValueError):
        return None


def _derive_sso_key(master_key: str) -> bytes:
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=SSO_HKDF_SALT,
        info=SSO_HKDF_INFO,
    ).derive(master_key.encode())


def _decode_sso_envelope(envelope: str) -> tuple[bytes, bytes]:
    parts = envelope.split(":")
    if len(parts) != SSO_ENVELOPE_PARTS or ":".join(parts[:SSO_HEADER_PARTS]) != SSO_ENVELOPE_HEADER:
        msg = "Unsupported SSO client-secret envelope"
        raise ValueError(msg)
    decoded_payloads: list[bytes] = []
    for value in parts[4:]:
        if not value or any(character not in SSO_BASE64URL_ALPHABET for character in value):
            msg = "Invalid base64url data in SSO client-secret envelope"
            raise ValueError(msg)
        try:
            decoded_payloads.append(base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True))
        except (binascii.Error, ValueError) as exc:
            msg = "Invalid base64url data in SSO client-secret envelope"
            raise ValueError(msg) from exc
    nonce, ciphertext = decoded_payloads
    if len(nonce) != SSO_NONCE_BYTES or len(ciphertext) < SSO_TAG_BYTES:
        msg = "Invalid SSO client-secret envelope payload"
        raise ValueError(msg)
    return nonce, ciphertext


def decrypt_sso_secret_with_key(envelope: str, key: str) -> str:
    """Decrypt an SSO client-secret envelope with an explicit master key."""
    nonce, ciphertext = _decode_sso_envelope(envelope)
    plaintext = AESGCM(_derive_sso_key(key)).decrypt(nonce, ciphertext, SSO_AAD)
    return plaintext.decode()


def decrypt_sso_secret_with_keys(envelope: str, keys: Sequence[str]) -> tuple[str, int]:
    """Decrypt an SSO envelope with the first key that opens it; return the plaintext and that key's index.

    Raises InvalidTag when the envelope is well formed but no key opens it, and ValueError when it is malformed.
    """
    nonce, ciphertext = _decode_sso_envelope(envelope)
    for index, key in enumerate(keys):
        try:
            return AESGCM(_derive_sso_key(key)).decrypt(nonce, ciphertext, SSO_AAD).decode(), index
        except (InvalidTag, UnicodeDecodeError):
            continue
    raise InvalidTag


def encrypt_sso_secret_with_key(plaintext: str, key: str) -> str:
    """Encrypt an SSO client secret using the application's current envelope format."""
    nonce = os.urandom(SSO_NONCE_BYTES)
    ciphertext = AESGCM(_derive_sso_key(key)).encrypt(nonce, plaintext.encode(), SSO_AAD)
    encoded_nonce = base64.urlsafe_b64encode(nonce).rstrip(b"=").decode()
    encoded_ciphertext = base64.urlsafe_b64encode(ciphertext).rstrip(b"=").decode()
    return f"{SSO_ENVELOPE_HEADER}:{encoded_nonce}:{encoded_ciphertext}"


def migrate_sso_secret(envelope: str, old_key: str, new_key: str) -> str | None:
    """Rewrap an SSO client-secret envelope under a replacement master key."""
    try:
        plaintext = decrypt_sso_secret_with_key(envelope, old_key)
        return encrypt_sso_secret_with_key(plaintext, new_key)
    except (InvalidTag, UnicodeDecodeError, ValueError):
        return None


def migrate_auth_settings(auth_settings: dict, old_key: str, new_key: str) -> tuple[dict, list[str]]:
    """Re-encrypt sensitive fields in auth_settings dict.

    Returns:
        Tuple of (migrated_settings, failed_fields) where failed_fields contains
        names of fields that could not be decrypted with the old key.
    """
    result = auth_settings.copy()
    failed_fields = []
    for field in SENSITIVE_AUTH_FIELDS:
        if result.get(field):
            new_value = migrate_value(result[field], old_key, new_key)
            if new_value:
                result[field] = new_value
            else:
                failed_fields.append(field)
    return result, failed_fields


def migrate_mcp_config(config: dict, old_key: str, new_key: str) -> tuple[dict, list[str]]:
    """Re-encrypt the secret values inside an mcp_server.config entry.

    Each value keeps its format. A value in neither format is legacy plaintext and is left alone.

    Returns:
        Tuple of (migrated_config, failed_fields) where failed_fields names
        values that look encrypted but cannot be decrypted with the old key.
    """
    result = json.loads(json.dumps(config))
    failed_fields = []
    for map_name in MCP_SECRET_CONFIG_MAPS:
        values = result.get(map_name)
        if not isinstance(values, dict):
            continue
        for name, value in values.items():
            if not isinstance(value, str) or not value or not looks_like_ciphertext(value):
                continue
            new_value = migrate_value(value, old_key, new_key)
            if new_value:
                values[name] = new_value
            else:
                failed_fields.append(f"{map_name}.{name}")
    args = result.get("args")
    for position in _argv_secret_positions(args):
        if not looks_like_ciphertext(args[position]):
            continue
        new_value = migrate_value(args[position], old_key, new_key)
        if new_value:
            args[position] = new_value
        else:
            failed_fields.append(f"args[{position}]")
    return result, failed_fields
