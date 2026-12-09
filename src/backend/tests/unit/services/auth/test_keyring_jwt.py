"""Tests for signing and verifying Langflow's own tokens through the keyring."""

import base64
import json
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from langflow.services.auth.keyring import (
    KeyringError,
    check_and_log,
    public_key_fallbacks,
    rsa_key_id,
    secret_key_id,
    sign_jwt,
    validate,
    verify_jwt,
)
from lfx.services.settings.auth import AuthSettings
from pydantic import SecretStr
from structlog import make_filtering_bound_logger, wrap_logger
from structlog.testing import LogCapture

_HS_ACTIVE = "a" * 40
_HS_OLD = "b" * 40
_HS_OTHER = "c" * 40


def _expiry(minutes: int = 5) -> datetime:
    return datetime.now(timezone.utc) + timedelta(minutes=minutes)


def _hs_service(tmp_path, active: str = _HS_ACTIVE, fallbacks: str = "", public_fallbacks: str = ""):
    settings = AuthSettings(CONFIG_DIR=str(tmp_path))
    settings.SECRET_KEY = SecretStr(active)
    settings.SECRET_KEY_FALLBACKS = SecretStr(fallbacks)
    settings.PUBLIC_KEY_FALLBACKS = public_fallbacks
    return SimpleNamespace(auth_settings=settings)


def _rsa_service(tmp_path, name: str, algorithm: str = "RS256", public_fallbacks: str = ""):
    directory = tmp_path / name
    directory.mkdir()
    settings = AuthSettings(CONFIG_DIR=str(directory), ALGORITHM=algorithm)
    settings.PUBLIC_KEY_FALLBACKS = public_fallbacks
    return SimpleNamespace(auth_settings=settings)


def _capture_logs(monkeypatch) -> LogCapture:
    capture = LogCapture()
    test_logger = wrap_logger(
        logging.getLogger(__name__), processors=[capture], wrapper_class=make_filtering_bound_logger(logging.DEBUG)
    )
    monkeypatch.setattr("langflow.services.auth.keyring.logger", test_logger)
    return capture


@pytest.mark.parametrize("algorithm", ["HS256", "RS256"])
def test_sign_sets_kid_to_active_key_id(tmp_path, algorithm):
    if algorithm == "HS256":
        service = _hs_service(tmp_path)
        expected = secret_key_id(_HS_ACTIVE)
    else:
        service = _rsa_service(tmp_path, "active")
        expected = rsa_key_id(service.auth_settings.PUBLIC_KEY)
    token = sign_jwt(service, {"sub": "u", "exp": _expiry()})
    assert jwt.get_unverified_header(token)["kid"] == expected
    assert verify_jwt(service, token)["sub"] == "u"


def test_verify_accepts_fallback_signed_token_with_kid(tmp_path):
    old = _hs_service(tmp_path, _HS_OLD)
    token = sign_jwt(old, {"sub": "u", "exp": _expiry()})
    rotated = _hs_service(tmp_path, _HS_ACTIVE, _HS_OLD)
    assert verify_jwt(rotated, token)["sub"] == "u"


def test_verify_accepts_fallback_signed_token_without_kid(tmp_path):
    token = jwt.encode({"sub": "u", "exp": _expiry()}, _HS_OLD, algorithm="HS256")
    assert "kid" not in jwt.get_unverified_header(token)
    rotated = _hs_service(tmp_path, _HS_ACTIVE, f"{_HS_OTHER},{_HS_OLD}")
    assert verify_jwt(rotated, token)["sub"] == "u"


def test_verify_without_kid_and_no_matching_key_raises_invalid_signature(tmp_path):
    token = jwt.encode({"sub": "u", "exp": _expiry()}, _HS_OTHER, algorithm="HS256")
    with pytest.raises(jwt.InvalidSignatureError):
        verify_jwt(_hs_service(tmp_path, _HS_ACTIVE, _HS_OLD), token)


def test_verify_unknown_kid_raises_invalid_signature(tmp_path, monkeypatch):
    capture = _capture_logs(monkeypatch)
    token = jwt.encode({"sub": "u", "exp": _expiry()}, _HS_OTHER, algorithm="HS256", headers={"kid": "foreign"})
    with pytest.raises(jwt.InvalidSignatureError):
        verify_jwt(_hs_service(tmp_path, _HS_ACTIVE, _HS_OLD), token)
    debug = [entry for entry in capture.entries if entry["log_level"] == "debug"]
    assert len(debug) == 1
    assert _HS_ACTIVE not in repr(capture.entries)
    assert _HS_OTHER not in repr(capture.entries)


def test_verify_known_kid_with_wrong_signature_does_not_try_other_keys(tmp_path):
    forged = jwt.encode(
        {"sub": "u", "exp": _expiry()}, _HS_OTHER, algorithm="HS256", headers={"kid": secret_key_id(_HS_ACTIVE)}
    )
    with pytest.raises(jwt.InvalidSignatureError):
        verify_jwt(_hs_service(tmp_path, _HS_ACTIVE, _HS_OTHER), forged)


def test_verify_non_string_kid_raises_decode_error(tmp_path):
    # PyJWT refuses to encode a non-string kid, so build the token by hand.
    def segment(data: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()

    token = f"{segment({'alg': 'HS256', 'typ': 'JWT', 'kid': 7})}.{segment({'sub': 'u'})}.c2ln"
    with pytest.raises(jwt.DecodeError):
        verify_jwt(_hs_service(tmp_path), token)


def test_verify_malformed_token_raises_decode_error(tmp_path):
    with pytest.raises(jwt.DecodeError):
        verify_jwt(_hs_service(tmp_path), "not-a-token")


def test_expired_fallback_token_raises_expired_signature(tmp_path):
    token = jwt.encode({"sub": "u", "exp": _expiry(-5)}, _HS_OLD, algorithm="HS256")
    with pytest.raises(jwt.ExpiredSignatureError):
        verify_jwt(_hs_service(tmp_path, _HS_ACTIVE, _HS_OLD), token)


def test_expired_option_passes_through_to_decode(tmp_path):
    token = jwt.encode({"sub": "u", "exp": _expiry(-5)}, _HS_OLD, algorithm="HS256")
    service = _hs_service(tmp_path, _HS_ACTIVE, _HS_OLD)
    claims = verify_jwt(service, token, options={"require": ["exp", "sub"], "verify_exp": False})
    assert claims["sub"] == "u"


@pytest.mark.parametrize("algorithm", ["RS256", "RS512"])
def test_verify_with_rsa_public_key_fallback(tmp_path, algorithm):
    old = _rsa_service(tmp_path, "old", algorithm)
    token = sign_jwt(old, {"sub": "u", "exp": _expiry()})
    legacy = jwt.encode({"sub": "u", "exp": _expiry()}, old.auth_settings.PRIVATE_KEY.get_secret_value(), algorithm)
    rotated = _rsa_service(tmp_path, "new", algorithm, public_fallbacks=old.auth_settings.PUBLIC_KEY)
    assert jwt.get_unverified_header(token)["alg"] == algorithm
    assert verify_jwt(rotated, token)["sub"] == "u"
    assert verify_jwt(rotated, legacy)["sub"] == "u"
    fresh = sign_jwt(rotated, {"sub": "u", "exp": _expiry()})
    assert jwt.get_unverified_header(fresh)["kid"] == rsa_key_id(rotated.auth_settings.PUBLIC_KEY)
    assert jwt.get_unverified_header(fresh)["kid"] != jwt.get_unverified_header(token)["kid"]
    unrelated = _rsa_service(tmp_path, "unrelated", algorithm)
    with pytest.raises(jwt.InvalidSignatureError):
        verify_jwt(unrelated, token)


def test_rsa_public_key_is_never_used_as_hmac_secret(tmp_path):
    rsa_service = _rsa_service(tmp_path, "rsa")
    public_pem = rsa_service.auth_settings.PUBLIC_KEY
    forged = jwt.encode({"sub": "u", "exp": _expiry()}, "x" * 40, algorithm="HS256")
    with pytest.raises(jwt.InvalidAlgorithmError):
        verify_jwt(rsa_service, forged)
    hs_service = _hs_service(tmp_path, _HS_ACTIVE, public_fallbacks=public_pem)
    with pytest.raises(jwt.InvalidSignatureError):
        verify_jwt(hs_service, forged)


def test_public_key_fallbacks_splits_pem_bundle_and_ignores_other_text(tmp_path):
    first = _rsa_service(tmp_path, "first").auth_settings.PUBLIC_KEY
    second = _rsa_service(tmp_path, "second").auth_settings.PUBLIC_KEY
    bundle = f"# retired keys\n{first}\nnoise between\n{second}\ntrailing"
    service = _hs_service(tmp_path, public_fallbacks=bundle)
    assert public_key_fallbacks(service) == (first.strip(), second.strip())
    assert public_key_fallbacks(_hs_service(tmp_path)) == ()


def test_rsa_key_id_matches_rfc7638_example():
    # Public modulus from the RFC 7638 section 3.1 example; not a secret.
    n = (
        "0vx7agoebGcQSuuPiLJXZptN9nndrQmbXEps2aiAFbWhM78LhWx4cbbfAAtV"  # pragma: allowlist secret
        "T86zwu1RK7aPFFxuhDR1L6tSoc_BJECPebWKRXjBZCiFV4n3oknjhMstn64t"  # pragma: allowlist secret
        "Z_2W-5JsGY4Hc5n9yBXArwl93lqt7_RN5w6Cf0h4QyQ5v-65YGjQR0_FDW2Q"  # pragma: allowlist secret
        "vzqY368QQMicAtaSqzs8KJZgnYb9c7d0zgdAZHzu6qMQvRL5hajrn1n91CbO"  # pragma: allowlist secret
        "pbISD08qNLyrdkt-bFTWhAI4vMQFh6WeZu0fM4lFd2NcRwr3XPksINHaQ-G_"  # pragma: allowlist secret
        "xBniIqbw0Ls1jF44-csFCur-kEgU8awapJzKnqDKgw"  # pragma: allowlist secret
    )

    def b64_int(value: str) -> int:
        return int.from_bytes(base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)), "big")

    key = rsa.RSAPublicNumbers(e=b64_int("AQAB"), n=b64_int(n)).public_key()
    pem = key.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    assert rsa_key_id(pem) == "NzbLsXh8uDCcd-6MNwXF4W_7noWXFZAfHkxZsRGC9Xs"


def test_validate_rejects_bad_or_duplicate_public_key_fallback(tmp_path):
    active = _rsa_service(tmp_path, "active")
    good = _rsa_service(tmp_path, "good").auth_settings.PUBLIC_KEY
    active.auth_settings.PUBLIC_KEY_FALLBACKS = good
    validate(active)

    active.auth_settings.PUBLIC_KEY_FALLBACKS = active.auth_settings.PUBLIC_KEY
    with pytest.raises(KeyringError, match=r"fallback 1\b") as same:
        validate(active)
    assert active.auth_settings.PUBLIC_KEY not in str(same.value)

    broken = "-----BEGIN PUBLIC KEY-----\nnot a key\n-----END PUBLIC KEY-----"
    active.auth_settings.PUBLIC_KEY_FALLBACKS = f"{good}\n{broken}"
    with pytest.raises(KeyringError, match=r"fallback 2\b") as bad:
        validate(active)
    assert "not a key" not in str(bad.value)


def test_validate_rejects_non_rsa_public_key_fallback(tmp_path):
    from cryptography.hazmat.primitives.asymmetric import ec

    ec_key = ec.generate_private_key(ec.SECP256R1()).public_key()
    pem = ec_key.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    active = _rsa_service(tmp_path, "active", public_fallbacks=pem)
    with pytest.raises(KeyringError, match=r"fallback 1\b"):
        validate(active)


def test_hs256_ignores_public_key_fallbacks_with_warning(tmp_path, monkeypatch):
    capture = _capture_logs(monkeypatch)
    public = _rsa_service(tmp_path, "rsa").auth_settings.PUBLIC_KEY
    service = _hs_service(tmp_path, public_fallbacks=public)
    check_and_log(service)
    warnings = [entry for entry in capture.entries if entry["log_level"] == "warning"]
    assert len(warnings) == 1
    assert "PUBLIC_KEY_FALLBACKS" in repr(warnings)
    assert "BEGIN" not in repr(capture.entries)
    token = sign_jwt(service, {"sub": "u", "exp": _expiry()})
    assert verify_jwt(service, token)["sub"] == "u"


@pytest.mark.parametrize("case", ["path", "truncated", "mismatched-end", "comment"])
def test_validate_rejects_text_outside_complete_pem_blocks(tmp_path, case):
    good = _rsa_service(tmp_path, "good").auth_settings.PUBLIC_KEY.strip()
    body = good.splitlines()[1]
    values = {
        "path": "/etc/keys/old_public.pem",
        "truncated": good.rsplit("\n", 1)[0],
        "mismatched-end": good.replace("END PUBLIC KEY", "END RSA PUBLIC KEY"),
        "comment": f"# retired key\n{good}",
    }
    service = _rsa_service(tmp_path, "active", public_fallbacks=values[case])
    with pytest.raises(KeyringError, match="LANGFLOW_PUBLIC_KEY_FALLBACKS") as error:
        validate(service)
    assert body not in str(error.value)
    assert "/etc/keys" not in str(error.value)


def test_check_and_log_names_rsa_key_ids_in_one_info_line(tmp_path, monkeypatch):
    capture = _capture_logs(monkeypatch)
    old = _rsa_service(tmp_path, "old").auth_settings.PUBLIC_KEY
    service = _rsa_service(tmp_path, "active", public_fallbacks=old)
    check_and_log(service)
    infos = [entry for entry in capture.entries if entry["log_level"] == "info"]
    assert len(infos) == 1
    output = repr(capture.entries)
    assert rsa_key_id(service.auth_settings.PUBLIC_KEY) in output
    assert rsa_key_id(old) in output
    assert "BEGIN" not in output
    assert service.auth_settings.PRIVATE_KEY.get_secret_value().splitlines()[1] not in output
    assert old.splitlines()[1] not in output
