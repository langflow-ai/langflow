"""Key derivation, the ``lf:v2:`` stored-value format, and ciphertext recognition.

This module imports only the standard library and ``cryptography``, so the keyring
and the offline secrets tools can both use it.

A stored ``aes-256-gcm`` value is ``lf:v2:<key ID>:<payload>``. The key ID names the
root key the value is under. The payload is the unpadded URL-safe base64 of the
12-byte nonce, the ciphertext, and the 16-byte tag. The associated data is
``lf:v2:<key ID>``, the text before the payload without the colon that ends it. Every
decryption failure raises ``InvalidToken``, as Fernet does.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os
import re
from typing import TYPE_CHECKING

from cryptography.exceptions import InvalidTag
from cryptography.fernet import InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

if TYPE_CHECKING:
    from collections.abc import Sequence

# Format names.
FERNET = "fernet"
AES_256_GCM = "aes-256-gcm"
SSO_AES_256_GCM = "sso-aes-256-gcm"
# Every stored value in a format starts with its prefix.
V2_PREFIX = "lf:v2:"
FERNET_PREFIX = "gAAAAA"
ROOT_KEY_HKDF_SALT = b"langflow/root-key/hkdf-salt/v1"
PURPOSE_CREDENTIAL_ENCRYPTION = b"langflow/credential-encryption/aes-256-gcm/v1"
PURPOSE_MAINTENANCE_SIGNING = b"langflow/maintenance-task-signing/hmac-sha256/v1"
PURPOSE_TOKEN_SIGNING = b"langflow/token-signing/hs256/v1"
FERNET_VERSION_BYTE = 0x80
FERNET_MIN_TOKEN_BYTES = 73  # version + timestamp + IV + one AES block + HMAC

_KEY_ID_CONTEXT = b"langflow/keyring/key-id/v1"
_KEY_ID_LENGTH = 16
_DERIVED_KEY_BYTES = 32
_NONCE_BYTES = 12
_TAG_BYTES = 16
_V2_VALUE = re.compile(re.escape(V2_PREFIX) + r"([0-9a-f]{16}):([A-Za-z0-9_-]+)")


class UnknownKeyIdError(InvalidToken):
    """An ``lf:v2:`` value names a key ID that no given root has.

    ``key_id`` is the ID the value names. Key IDs are not secret.
    """

    def __init__(self, key_id: str) -> None:
        super().__init__(f"No root key has key ID {key_id}")
        self.key_id = key_id


def key_id(root: str) -> str:
    """Return the non-secret ID of a root key."""
    return hmac.new(_KEY_ID_CONTEXT, root.encode(), hashlib.sha256).hexdigest()[:_KEY_ID_LENGTH]


def derive_key(root: str, purpose: bytes) -> bytes:
    """Derive the 32-byte key for one purpose from a root key, used exactly as configured."""
    return HKDF(
        algorithm=hashes.SHA256(),
        length=_DERIVED_KEY_BYTES,
        salt=ROOT_KEY_HKDF_SALT,
        info=purpose,
    ).derive(root.encode())


def _associated_data(named_id: str) -> bytes:
    return f"{V2_PREFIX}{named_id}".encode()


def _parse_v2(value: object) -> tuple[str, bytes] | None:
    """Return the key ID and decoded payload of a well-formed ``lf:v2:`` value, else None."""
    if not isinstance(value, str):
        return None
    match = _V2_VALUE.fullmatch(value)
    if match is None:
        return None
    named_id, payload = match.groups()
    try:
        sealed = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
    except (binascii.Error, ValueError):
        return None
    # A decoder ignores the unused low bits of the last character, so several payloads decode to the
    # same bytes. Only the one this module writes is accepted, so each value has one spelling.
    if base64.urlsafe_b64encode(sealed).rstrip(b"=").decode() != payload:
        return None
    if len(sealed) < _NONCE_BYTES + _TAG_BYTES:
        return None
    return named_id, sealed


def encrypt_v2(plaintext: bytes, root: str) -> str:
    """Encrypt under the root's derived credential-encryption key and return an ``lf:v2:`` value."""
    named_id = key_id(root)
    nonce = os.urandom(_NONCE_BYTES)
    sealed = AESGCM(derive_key(root, PURPOSE_CREDENTIAL_ENCRYPTION)).encrypt(
        nonce, plaintext, _associated_data(named_id)
    )
    payload = base64.urlsafe_b64encode(nonce + sealed).rstrip(b"=").decode()
    return f"{V2_PREFIX}{named_id}:{payload}"


def _index_of_root(roots: Sequence[str], named_id: str) -> int | None:
    for index, root in enumerate(roots):
        try:
            if key_id(root) == named_id:
                return index
        except UnicodeError:
            continue  # a root that cannot be encoded wrote no value
    return None


def decrypt_v2(value: str, roots: Sequence[str]) -> tuple[bytes, int]:
    """Open an ``lf:v2:`` value with the root its key ID names; return the plaintext and that root's index.

    No other root is tried. Raises ``UnknownKeyIdError`` when the value is well formed and no
    root has the ID it names, and plain ``InvalidToken`` when it is malformed or its tag does not verify.
    """
    parsed = _parse_v2(value)
    if parsed is None:
        raise InvalidToken
    named_id, sealed = parsed
    index = _index_of_root(roots, named_id)
    if index is None:
        raise UnknownKeyIdError(named_id)
    aesgcm = AESGCM(derive_key(roots[index], PURPOSE_CREDENTIAL_ENCRYPTION))
    try:
        plaintext = aesgcm.decrypt(sealed[:_NONCE_BYTES], sealed[_NONCE_BYTES:], _associated_data(named_id))
    except InvalidTag:
        raise InvalidToken from None
    return plaintext, index


def v2_key_id(value: object) -> str | None:
    """Return the key ID a well-formed ``lf:v2:`` value names, else None."""
    parsed = _parse_v2(value)
    return parsed[0] if parsed is not None else None


def looks_like_fernet_token(value: object) -> bool:
    """Tell a Fernet token from a plaintext value without knowing the key.

    mcp_server.config can hold plaintext values written before encryption
    shipped, and those must be left alone rather than counted as failures.
    """
    if not isinstance(value, str):
        return False
    try:
        raw = base64.urlsafe_b64decode(value.encode() + b"=" * (-len(value) % 4))
    except (binascii.Error, ValueError):
        return False
    return len(raw) >= FERNET_MIN_TOKEN_BYTES and raw[0] == FERNET_VERSION_BYTE


def value_format(value: object) -> str | None:
    """Name the format of a stored value by its structure alone: ``AES_256_GCM``, ``FERNET``, or None.

    A value that starts with ``lf:v2:`` but is not well formed is None, never Fernet.
    """
    if isinstance(value, str) and value.startswith(V2_PREFIX):
        return AES_256_GCM if _parse_v2(value) is not None else None
    return FERNET if looks_like_fernet_token(value) else None


def looks_like_ciphertext(value: object) -> bool:
    """Tell a stored value in either format from plaintext, by structure."""
    return value_format(value) is not None


def ciphertext_prefix(value: object) -> str | None:
    """Return ``V2_PREFIX`` or ``FERNET_PREFIX`` when a string starts with one, else None.

    This checks the prefix only, for code that treats any value with one as encrypted.
    """
    if isinstance(value, str):
        for prefix in (V2_PREFIX, FERNET_PREFIX):
            if value.startswith(prefix):
                return prefix
    return None
