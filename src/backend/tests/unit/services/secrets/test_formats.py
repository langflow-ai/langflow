"""The format module: key derivation, the lf:v2: stored-value format, and ciphertext recognition."""

import ast
import base64
import re
import sys
from pathlib import Path

import pytest
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from langflow.services.auth import keyring
from langflow.services.secrets import crypto, formats
from langflow.services.secrets.formats import (
    AES_256_GCM,
    FERNET,
    FERNET_PREFIX,
    PURPOSE_CREDENTIAL_ENCRYPTION,
    PURPOSE_MAINTENANCE_SIGNING,
    PURPOSE_TOKEN_SIGNING,
    V2_PREFIX,
    UnknownKeyIdError,
    ciphertext_prefix,
    decrypt_v2,
    derive_key,
    encrypt_v2,
    key_id,
    looks_like_ciphertext,
    v2_key_id,
    value_format,
)

ROOT = "langflow-test-root-key-0123456789abcdef"  # pragma: allowlist secret
ROOT_ID = "83027ee63a9150f8"
OTHER = "langflow-other-root-key-0123456789abcdef"  # pragma: allowlist secret
# Base64url payloads without padding: one long enough to hold a nonce and a tag, one a byte short.
P64 = base64.urlsafe_b64encode(bytes(40)).rstrip(b"=").decode()
SHORT64 = base64.urlsafe_b64encode(bytes(27)).rstrip(b"=").decode()


def _split(value: str) -> tuple[str, bytes]:
    header, payload = value.rsplit(":", 1)
    return header, base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))


def _join(header: str, raw: bytes) -> str:
    return f"{header}:{base64.urlsafe_b64encode(raw).rstrip(b'=').decode()}"


def test_key_id_known_answer():
    assert key_id(ROOT) == ROOT_ID


def test_key_id_matches_keyring():
    assert key_id(ROOT) == keyring.secret_key_id(ROOT)


@pytest.mark.parametrize(
    ("purpose", "expected"),
    [
        (
            PURPOSE_CREDENTIAL_ENCRYPTION,
            "7c65f85d30da90ed44d919c3fc54a08ba0b736e15ab0d4f127ed23ce7782ccc7",  # pragma: allowlist secret
        ),
        (
            PURPOSE_MAINTENANCE_SIGNING,
            "ecc471f16a844bc53c5aeeefe5055e2931a1478d6bf4725f11f952391ad9688a",  # pragma: allowlist secret
        ),
        (
            PURPOSE_TOKEN_SIGNING,
            "b2784db71fa493d1fb6308e8061578a8a7d1ae6412a82a663206c2fc8d43038b",  # pragma: allowlist secret
        ),
    ],
    ids=["credential-encryption", "maintenance-signing", "token-signing"],
)
def test_derive_key_known_answers(purpose, expected):
    assert derive_key(ROOT, purpose).hex() == expected


def test_derive_key_uses_the_root_verbatim():
    assert derive_key(ROOT + "\n", PURPOSE_CREDENTIAL_ENCRYPTION) != derive_key(ROOT, PURPOSE_CREDENTIAL_ENCRYPTION)


def test_round_trip():
    assert decrypt_v2(encrypt_v2(b"s3cret", ROOT), [ROOT]) == (b"s3cret", 0)


def test_stored_text_shape():
    assert re.fullmatch(r"lf:v2:83027ee63a9150f8:[A-Za-z0-9_-]+", encrypt_v2(b"x", ROOT))


def test_payload_is_nonce_ciphertext_tag_with_the_header_as_associated_data():
    header, raw = _split(encrypt_v2(b"s3cret", ROOT))
    assert header == f"lf:v2:{ROOT_ID}"
    assert len(raw) == 12 + len(b"s3cret") + 16
    aesgcm = AESGCM(derive_key(ROOT, PURPOSE_CREDENTIAL_ENCRYPTION))
    assert aesgcm.decrypt(raw[:12], raw[12:], header.encode()) == b"s3cret"


def test_two_encryptions_differ():
    assert encrypt_v2(b"x", ROOT) != encrypt_v2(b"x", ROOT)


def test_empty_plaintext_has_a_28_byte_payload_and_is_ciphertext():
    value = encrypt_v2(b"", ROOT)
    assert len(_split(value)[1]) == 28
    assert value_format(value) == AES_256_GCM
    assert looks_like_ciphertext(value)
    assert v2_key_id(value) == ROOT_ID
    assert ciphertext_prefix(value) == V2_PREFIX
    assert decrypt_v2(value, [ROOT]) == (b"", 0)


def test_opens_with_the_named_root_among_several():
    value = encrypt_v2(b"s3cret", ROOT)
    assert decrypt_v2(value, [OTHER, ROOT]) == (b"s3cret", 1)


def test_whitespace_root_is_the_same_active_or_fallback():
    root = ROOT + "\n"
    value = encrypt_v2(b"s3cret", root)
    assert v2_key_id(value) == key_id(root) == keyring.secret_key_id(root)
    assert decrypt_v2(value, [root]) == (b"s3cret", 0)
    assert decrypt_v2(value, [OTHER, root]) == (b"s3cret", 1)
    with pytest.raises(UnknownKeyIdError):
        decrypt_v2(value, [ROOT])  # the stripped root is a different key


def test_unknown_key_id_raises_with_the_id():
    value = encrypt_v2(b"s3cret", ROOT)
    with pytest.raises(UnknownKeyIdError) as exc_info:
        decrypt_v2(value, [OTHER])
    assert exc_info.value.key_id == ROOT_ID
    assert isinstance(exc_info.value, InvalidToken)


@pytest.mark.parametrize("damage", ["tag", "nonce", "ciphertext", "key_id"])
def test_tampering_raises_invalid_token(damage):
    header, raw = _split(encrypt_v2(b"s3cret", ROOT))
    if damage == "key_id":
        value = _join(f"lf:v2:{key_id(OTHER)}", raw)  # names a root that is present, so the tag decides
    else:
        start = {"nonce": 0, "ciphertext": 12, "tag": len(raw) - 16}[damage]
        value = _join(header, raw[:start] + bytes([raw[start] ^ 1]) + raw[start + 1 :])
    with pytest.raises(InvalidToken) as exc_info:
        decrypt_v2(value, [ROOT, OTHER])
    assert not isinstance(exc_info.value, UnknownKeyIdError)


@pytest.mark.parametrize(
    "value",
    [
        "lf:v2:",
        "lf:v2:83027ee63a9150f8:",
        "lf:v2:83027EE63A9150F8:" + P64,
        "lf:v2:83027ee63a9150f:" + P64,
        "lf:v2:83027ee63a9150f8:not base64!",
        "lf:v2:83027ee63a9150f8:" + SHORT64,
        "lf:v2:83027ee63a9150f8:" + P64 + "=",
        "lf:v2:83027ee63a9150f8:" + P64 + "\n",
    ],
)
def test_malformed_values(value):
    assert value_format(value) is None
    assert v2_key_id(value) is None
    assert not looks_like_ciphertext(value)
    assert ciphertext_prefix(value) == "lf:v2:"
    with pytest.raises(InvalidToken) as exc_info:
        decrypt_v2(value, [ROOT])
    assert type(exc_info.value) is InvalidToken


_BASE64URL_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"  # pragma: allowlist secret


# A 28-byte overhead plus 3 bytes of plaintext gives a payload of 2 mod 4 characters, and plus 1 byte, 3 mod 4.
@pytest.mark.parametrize(("plaintext", "remainder"), [(b"abc", 2), (b"a", 3)], ids=["2-mod-4", "3-mod-4"])
def test_only_the_canonical_payload_opens(plaintext, remainder):
    value = encrypt_v2(plaintext, ROOT)
    header, payload = value.rsplit(":", 1)
    assert len(payload) % 4 == remainder
    raw = _split(value)[1]
    # Base64 decoders ignore the unused low bits of the last character, so other final characters decode the same.
    aliases = [
        f"{header}:{payload[:-1]}{char}"
        for char in _BASE64URL_ALPHABET
        if char != payload[-1] and _split(f"{header}:{payload[:-1]}{char}")[1] == raw
    ]
    assert len(aliases) == {2: 15, 3: 3}[remainder]
    for alias in aliases:
        assert value_format(alias) is None
        assert v2_key_id(alias) is None
        with pytest.raises(InvalidToken) as exc_info:
            decrypt_v2(alias, [ROOT])
        assert type(exc_info.value) is InvalidToken
    padded = payload + "=" * (-len(payload) % 4)
    with pytest.raises(InvalidToken) as exc_info:
        decrypt_v2(f"{header}:{padded}", [ROOT])
    assert type(exc_info.value) is InvalidToken
    assert decrypt_v2(value, [ROOT]) == (plaintext, 0)


def test_value_format():
    v2 = encrypt_v2(b"x", ROOT)
    fernet = Fernet(Fernet.generate_key()).encrypt(b"x").decode()
    assert value_format(v2) == AES_256_GCM
    assert value_format(fernet) == FERNET
    assert looks_like_ciphertext(v2)
    assert looks_like_ciphertext(fernet)
    for value in ("plain", "", None, 5, fernet.encode()):
        assert value_format(value) is None
        assert not looks_like_ciphertext(value)


def test_ciphertext_prefix():
    assert ciphertext_prefix("gAAAAAxyz") == FERNET_PREFIX
    assert ciphertext_prefix("lf:v2:x") == V2_PREFIX
    for value in ("plain", None, b"gAAAAA"):
        assert ciphertext_prefix(value) is None


def test_crypto_reexports_the_moved_names():
    assert crypto.looks_like_fernet_token is formats.looks_like_fernet_token
    assert crypto.FERNET_VERSION_BYTE == formats.FERNET_VERSION_BYTE == 0x80
    assert crypto.FERNET_MIN_TOKEN_BYTES == formats.FERNET_MIN_TOKEN_BYTES == 73


def test_module_imports_nothing_from_langflow():
    tree = ast.parse(Path(formats.__file__).read_text(encoding="utf-8"))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            # A relative import would resolve inside the langflow package.
            modules.add(node.module if node.level == 0 and node.module else "langflow")
    roots = {module.split(".")[0] for module in modules}
    assert "langflow" not in roots
    assert roots <= {*sys.stdlib_module_names, "cryptography"}
