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
    token_signing_roots,
    validate,
    verify_jwt,
)
from langflow.services.secrets.formats import PURPOSE_TOKEN_SIGNING, derive_key
from lfx.services.settings.auth import AuthSettings
from pydantic import SecretStr
from structlog import make_filtering_bound_logger, wrap_logger
from structlog.testing import LogCapture

_HS_ACTIVE = "a" * 40
_HS_OLD = "b" * 40
_HS_OTHER = "c" * 40
_HS_SIGNING = "d" * 40
_HS_SIGNING_OLD = "e" * 40


def _expiry(minutes: int = 5) -> datetime:
    return datetime.now(timezone.utc) + timedelta(minutes=minutes)


def _claims() -> dict:
    return {"sub": "u", "exp": _expiry()}


def _derived(root: str) -> bytes:
    """The key an HS256 token is signed with in derived mode."""
    return derive_key(root, PURPOSE_TOKEN_SIGNING)


def _hs_service(
    tmp_path,
    active: str = _HS_ACTIVE,
    fallbacks: str = "",
    public_fallbacks: str = "",
    *,
    key_mode: str = "derived",
    signing_key: str = "",
    signing_fallbacks: str = "",
):
    settings = AuthSettings(CONFIG_DIR=str(tmp_path))
    settings.SECRET_KEY = SecretStr(active)
    settings.SECRET_KEY_FALLBACKS = SecretStr(fallbacks)
    settings.PUBLIC_KEY_FALLBACKS = public_fallbacks
    settings.SECRET_KEY_MODE = key_mode
    settings.TOKEN_SIGNING_KEY = SecretStr(signing_key)
    settings.TOKEN_SIGNING_KEY_FALLBACKS = SecretStr(signing_fallbacks)
    return SimpleNamespace(auth_settings=settings)


def _rsa_service(
    tmp_path,
    name: str,
    algorithm: str = "RS256",
    public_fallbacks: str = "",
    *,
    key_mode: str = "derived",
    signing_key: str = "",
    signing_fallbacks: str = "",
):
    directory = tmp_path / name
    directory.mkdir()
    settings = AuthSettings(CONFIG_DIR=str(directory), ALGORITHM=algorithm)
    settings.PUBLIC_KEY_FALLBACKS = public_fallbacks
    settings.SECRET_KEY_MODE = key_mode
    settings.TOKEN_SIGNING_KEY = SecretStr(signing_key)
    settings.TOKEN_SIGNING_KEY_FALLBACKS = SecretStr(signing_fallbacks)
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


@pytest.mark.parametrize("form", ["root", "derived"])
def test_verify_known_kid_with_wrong_signature_does_not_try_other_keys(tmp_path, form):
    # Signed by a listed fallback, in either form, but naming the active key.
    signing_key = _HS_OTHER if form == "root" else _derived(_HS_OTHER)
    forged = jwt.encode(_claims(), signing_key, algorithm="HS256", headers={"kid": secret_key_id(_HS_ACTIVE)})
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
    service = _hs_service(tmp_path, active="a" * 43, public_fallbacks=public)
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


def test_derived_mode_signs_with_the_derived_key_and_a_kid(tmp_path):
    token = sign_jwt(_hs_service(tmp_path), _claims())
    assert jwt.get_unverified_header(token)["kid"] == secret_key_id(_HS_ACTIVE)
    assert jwt.decode(token, _derived(_HS_ACTIVE), algorithms=["HS256"])["sub"] == "u"
    with pytest.raises(jwt.InvalidSignatureError):
        jwt.decode(token, _HS_ACTIVE, algorithms=["HS256"])


def test_legacy_mode_signs_with_the_secret_key_and_no_kid(tmp_path):
    token = sign_jwt(_hs_service(tmp_path, key_mode="legacy"), _claims())
    assert "kid" not in jwt.get_unverified_header(token)
    assert jwt.decode(token, _HS_ACTIVE, algorithms=["HS256"])["sub"] == "u"
    with pytest.raises(jwt.InvalidSignatureError):
        jwt.decode(token, _derived(_HS_ACTIVE), algorithms=["HS256"])


def test_each_mode_verifies_the_other(tmp_path):
    derived = _hs_service(tmp_path)
    legacy = _hs_service(tmp_path, key_mode="legacy")
    for signer, verifier in ((derived, legacy), (legacy, derived)):
        assert verify_jwt(verifier, sign_jwt(signer, _claims()))["sub"] == "u"


def test_token_without_kid_never_verifies_against_a_derived_key(tmp_path):
    service = _hs_service(tmp_path, _HS_ACTIVE, _HS_OLD, signing_fallbacks=_HS_SIGNING_OLD)
    for root in (_HS_ACTIVE, _HS_OLD, _HS_SIGNING_OLD):
        token = jwt.encode(_claims(), _derived(root), algorithm="HS256")
        with pytest.raises(jwt.InvalidSignatureError):
            verify_jwt(service, token)


def test_token_with_kid_signed_by_the_root_itself_is_rejected(tmp_path):
    service = _hs_service(tmp_path, _HS_ACTIVE, _HS_OLD, signing_fallbacks=_HS_SIGNING_OLD)
    for root in (_HS_ACTIVE, _HS_OLD, _HS_SIGNING_OLD):
        token = jwt.encode(_claims(), root, algorithm="HS256", headers={"kid": secret_key_id(root)})
        with pytest.raises(jwt.InvalidSignatureError):
            verify_jwt(service, token)


def test_token_under_a_secret_fallback_verifies(tmp_path):
    with_kid = sign_jwt(_hs_service(tmp_path, _HS_OLD), _claims())
    assert jwt.get_unverified_header(with_kid)["kid"] == secret_key_id(_HS_OLD)
    assert jwt.decode(with_kid, _derived(_HS_OLD), algorithms=["HS256"])["sub"] == "u"
    without_kid = jwt.encode(_claims(), _HS_OLD, algorithm="HS256")
    rotated = _hs_service(tmp_path, _HS_ACTIVE, f"{_HS_OTHER},{_HS_OLD}")
    for token in (with_kid, without_kid):
        assert verify_jwt(rotated, token)["sub"] == "u"


def test_token_signing_key_signs_and_names_its_own_id(tmp_path):
    service = _hs_service(tmp_path, signing_key=_HS_SIGNING)
    token = sign_jwt(service, _claims())
    assert jwt.get_unverified_header(token)["kid"] == secret_key_id(_HS_SIGNING)
    assert jwt.decode(token, _derived(_HS_SIGNING), algorithms=["HS256"])["sub"] == "u"
    for wrong in (_HS_SIGNING, _derived(_HS_ACTIVE), _HS_ACTIVE):
        with pytest.raises(jwt.InvalidSignatureError):
            jwt.decode(token, wrong, algorithms=["HS256"])
    assert verify_jwt(service, token)["sub"] == "u"


def test_secret_key_verifies_nothing_once_a_signing_key_is_set(tmp_path):
    service = _hs_service(tmp_path, _HS_ACTIVE, _HS_OLD, signing_key=_HS_SIGNING)
    tokens = (
        sign_jwt(_hs_service(tmp_path, _HS_ACTIVE), _claims()),
        sign_jwt(_hs_service(tmp_path, _HS_ACTIVE, key_mode="legacy"), _claims()),
        sign_jwt(_hs_service(tmp_path, _HS_OLD), _claims()),
        jwt.encode(_claims(), _HS_OLD, algorithm="HS256"),
    )
    for token in tokens:
        with pytest.raises(jwt.InvalidSignatureError):
            verify_jwt(service, token)


def test_secret_key_listed_as_a_signing_fallback_verifies_both_forms(tmp_path):
    service = _hs_service(tmp_path, signing_key=_HS_SIGNING, signing_fallbacks=_HS_ACTIVE)
    with_kid = sign_jwt(_hs_service(tmp_path), _claims())
    without_kid = sign_jwt(_hs_service(tmp_path, key_mode="legacy"), _claims())
    for token in (with_kid, without_kid):
        assert verify_jwt(service, token)["sub"] == "u"


def test_token_without_kid_never_verifies_under_the_active_signing_key_itself(tmp_path):
    # No process ever signs a token with no kid under the token-signing key: a legacy-mode process
    # refuses to start with one set, and a released version knows nothing of it.
    service = _hs_service(tmp_path, signing_key=_HS_SIGNING, signing_fallbacks=f"{_HS_ACTIVE},{_HS_SIGNING_OLD}")
    with pytest.raises(jwt.InvalidSignatureError):
        verify_jwt(service, jwt.encode(_claims(), _HS_SIGNING, algorithm="HS256"))
    # Each token-signing fallback still verifies a token with no kid, because a released version
    # signed with the secret key, which the runbook lists there.
    for fallback in (_HS_ACTIVE, _HS_SIGNING_OLD):
        assert verify_jwt(service, jwt.encode(_claims(), fallback, algorithm="HS256"))["sub"] == "u"
    # With no token-signing key, the secret key itself still verifies a token with no kid.
    assert verify_jwt(_hs_service(tmp_path), jwt.encode(_claims(), _HS_ACTIVE, algorithm="HS256"))["sub"] == "u"


def test_signing_key_runbook_keeps_every_earlier_token_valid(tmp_path):
    before = _hs_service(tmp_path)
    stage = _hs_service(tmp_path, signing_fallbacks=_HS_SIGNING)
    switch = _hs_service(tmp_path, signing_key=_HS_SIGNING, signing_fallbacks=_HS_ACTIVE)
    retire = _hs_service(tmp_path, signing_key=_HS_SIGNING)
    released = jwt.encode(_claims(), _HS_ACTIVE, algorithm="HS256")  # as a released version signs
    issued = {name: sign_jwt(service, _claims()) for name, service in (("before", before), ("stage", stage))}
    issued["switch"] = sign_jwt(switch, _claims())
    assert jwt.get_unverified_header(issued["stage"])["kid"] == secret_key_id(_HS_ACTIVE)
    assert jwt.get_unverified_header(issued["switch"])["kid"] == secret_key_id(_HS_SIGNING)

    # During each rollout, processes on the old and new configuration accept each other's tokens.
    for token in (released, issued["before"], issued["stage"], issued["switch"]):
        assert verify_jwt(stage, token)["sub"] == "u"
        assert verify_jwt(switch, token)["sub"] == "u"
    for token in (released, issued["before"], issued["stage"]):
        assert verify_jwt(before, token)["sub"] == "u"

    # Retire comes after the token lifetime, when only tokens from the token-signing key are left.
    assert verify_jwt(retire, issued["switch"])["sub"] == "u"
    assert verify_jwt(switch, sign_jwt(retire, _claims()))["sub"] == "u"
    for token in (released, issued["before"], issued["stage"]):
        with pytest.raises(jwt.InvalidSignatureError):
            verify_jwt(retire, token)


def test_roots_order_and_dedupe(tmp_path):
    no_signing_key = _hs_service(
        tmp_path,
        _HS_ACTIVE,
        f"{_HS_OLD},{_HS_OTHER}",
        signing_fallbacks=f"{_HS_SIGNING_OLD},,{_HS_OLD},{_HS_SIGNING_OLD}",
    )
    assert token_signing_roots(no_signing_key) == (_HS_ACTIVE, _HS_SIGNING_OLD, _HS_OLD, _HS_OTHER)

    with_signing_key = _hs_service(
        tmp_path, _HS_ACTIVE, _HS_OLD, signing_key=_HS_SIGNING, signing_fallbacks=f"{_HS_ACTIVE},{_HS_SIGNING_OLD}"
    )
    assert token_signing_roots(with_signing_key) == (_HS_SIGNING, _HS_ACTIVE, _HS_SIGNING_OLD)
    assert token_signing_roots(_hs_service(tmp_path, _HS_ACTIVE, _HS_OLD, signing_key=_HS_SIGNING)) == (_HS_SIGNING,)

    # Roots are used exactly as configured. A blank token-signing key is not set.
    padded = _HS_SIGNING + "\n"
    assert token_signing_roots(_hs_service(tmp_path, signing_key=padded)) == (padded,)
    assert token_signing_roots(_hs_service(tmp_path, signing_key=" \n")) == (_HS_ACTIVE,)


@pytest.mark.parametrize("key_mode", ["derived", "legacy"])
@pytest.mark.parametrize("algorithm", ["RS256", "RS512"])
def test_rs256_is_unchanged_in_both_modes(tmp_path, algorithm, key_mode):
    service = _rsa_service(tmp_path, "active", algorithm, key_mode=key_mode)
    public_key = service.auth_settings.PUBLIC_KEY
    token = sign_jwt(service, _claims())
    header = jwt.get_unverified_header(token)
    assert header["alg"] == algorithm
    assert header["kid"] == rsa_key_id(public_key)
    assert jwt.decode(token, public_key, algorithms=[algorithm])["sub"] == "u"
    assert verify_jwt(service, token)["sub"] == "u"
    legacy_token = jwt.encode(_claims(), service.auth_settings.PRIVATE_KEY.get_secret_value(), algorithm)
    assert verify_jwt(service, legacy_token)["sub"] == "u"


def test_rs256_ignores_signing_settings_with_a_warning(tmp_path, monkeypatch):
    capture = _capture_logs(monkeypatch)
    service = _rsa_service(tmp_path, "active", signing_key=_HS_SIGNING, signing_fallbacks=_HS_SIGNING_OLD)
    check_and_log(service)
    warnings = [entry for entry in capture.entries if entry["log_level"] == "warning"]
    assert len(warnings) == 1
    assert "LANGFLOW_TOKEN_SIGNING_KEY" in warnings[0]["event"]
    assert "LANGFLOW_TOKEN_SIGNING_KEY_FALLBACKS" in warnings[0]["event"]
    assert _HS_SIGNING not in repr(capture.entries)
    assert _HS_SIGNING_OLD not in repr(capture.entries)

    token = sign_jwt(service, _claims())
    assert jwt.get_unverified_header(token)["kid"] == rsa_key_id(service.auth_settings.PUBLIC_KEY)
    assert verify_jwt(service, token)["sub"] == "u"
    with pytest.raises(jwt.InvalidSignatureError):
        verify_jwt(
            service,
            jwt.encode(
                _claims(), _derived(_HS_SIGNING), algorithm="HS256", headers={"kid": secret_key_id(_HS_SIGNING)}
            ),
        )
    with pytest.raises(jwt.InvalidAlgorithmError):
        verify_jwt(service, jwt.encode(_claims(), _HS_SIGNING, algorithm="HS256"))
