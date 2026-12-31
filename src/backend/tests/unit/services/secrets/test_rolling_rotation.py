"""A full rolling rotation: processes on neighboring configurations read each other's values and tokens.

C0 is the old configuration, C1 stages the new key as a fallback, C2 switches the active key and keeps the old
one as a fallback, and C3 retires the old key. During a rolling restart only neighbors run side by side.
"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import jwt
import pytest
from cryptography.fernet import Fernet
from langflow.services.auth.keyring import decryptor, encryptor, secret_key_id, sign_jwt, verify_jwt
from langflow.services.secrets.crypto import decrypt_sso_secret_with_key, decrypt_with_key
from langflow.services.secrets.formats import AES_256_GCM
from langflow.services.secrets.online import reencrypt
from langflow.services.secrets.rotation import audit
from lfx.services.settings.auth import AuthSettings
from pydantic import SecretStr
from sqlalchemy import text


def _hs_service(tmp_path, name: str, active: str, fallbacks: str = ""):
    directory = tmp_path / name
    directory.mkdir()
    settings = AuthSettings(CONFIG_DIR=str(directory))
    settings.SECRET_KEY = SecretStr(active)
    settings.SECRET_KEY_FALLBACKS = SecretStr(fallbacks)
    return SimpleNamespace(auth_settings=settings)


def _rsa_service(tmp_path, name: str, algorithm: str = "RS256", *, pair=None, public_fallbacks: str = ""):
    """Build a service. Without ``pair`` it generates a key pair; with one it uses that (private, public) pair."""
    directory = tmp_path / name
    directory.mkdir()
    settings = AuthSettings(CONFIG_DIR=str(directory), ALGORITHM=algorithm)
    if pair is not None:
        settings.PRIVATE_KEY = SecretStr(pair[0])
        settings.PUBLIC_KEY = pair[1]
    settings.PUBLIC_KEY_FALLBACKS = public_fallbacks
    return SimpleNamespace(auth_settings=settings)


def _pair(service) -> tuple[str, str]:
    return service.auth_settings.PRIVATE_KEY.get_secret_value(), service.auth_settings.PUBLIC_KEY


def _claims() -> dict:
    return {"sub": "user", "exp": datetime.now(timezone.utc) + timedelta(minutes=5)}


def _neighbors_interoperate(left, right) -> None:
    """A value or token either side makes opens under the other, in both directions."""
    for writer, reader in ((left, right), (right, left)):
        value = encryptor(writer).encrypt(b"value")
        assert decryptor(reader).decrypt(value) == b"value"
        token = sign_jwt(writer, _claims())
        assert verify_jwt(reader, token)["sub"] == "user"


def test_rolling_secret_key_rotation(tmp_path, seeded_engine):
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    c0 = _hs_service(tmp_path, "c0", old)
    c1 = _hs_service(tmp_path, "c1", old, new)
    c2 = _hs_service(tmp_path, "c2", new, old)
    c3 = _hs_service(tmp_path, "c3", new)

    _neighbors_interoperate(c0, c1)
    _neighbors_interoperate(c1, c2)

    # The database holds values written under the old key while C0 and C1 served.
    engine = seeded_engine(tmp_path, old)
    with engine.connect() as conn:
        before = audit(conn, new, fallbacks=(old,))
    assert before.under_fallback > 0
    assert before.by_key == {secret_key_id(old): before.encrypted}

    # C2 serves, then the operator re-encrypts with C2's keys.
    report = reencrypt(engine=engine, active_key=new, fallback_keys=(old,), encryption_format=AES_256_GCM)
    assert report.reencrypted == before.encrypted
    with engine.connect() as conn:
        after = audit(conn, new, fallbacks=(old,))
    assert after.under_fallback == 0
    assert after.encrypted == before.encrypted
    assert after.by_key == {secret_key_id(new): before.encrypted}

    # C3 holds only the new key. It opens every stored value and verifies what C2 signed.
    with engine.connect() as conn:
        retired = audit(conn, new)
        assert retired.failures == []
        assert retired.encrypted == before.encrypted
        assert retired.under_fallback == 0
        stored = conn.execute(text("SELECT value FROM variable WHERE id = '0'")).scalar_one()
        sso = conn.execute(text("SELECT client_secret_encrypted FROM sso_config")).scalar_one()
    assert decrypt_with_key(stored, new) == "private-0"
    assert decrypt_sso_secret_with_key(sso, new) == "private-sso"
    assert verify_jwt(c3, sign_jwt(c2, _claims()))["sub"] == "user"
    assert decryptor(c3).decrypt(encryptor(c2).encrypt(b"value")) == b"value"
    # C3 rejects a token only the retired key signs.
    with pytest.raises(jwt.InvalidSignatureError):
        verify_jwt(c3, sign_jwt(c0, _claims()))


@pytest.mark.parametrize("algorithm", ["RS256", "RS512"])
def test_rolling_private_key_rotation(tmp_path, algorithm):
    old_pair = _pair(_rsa_service(tmp_path, "old", algorithm))
    new_pair = _pair(_rsa_service(tmp_path, "new", algorithm))
    c0 = _rsa_service(tmp_path, "c0", algorithm, pair=old_pair)
    c1 = _rsa_service(tmp_path, "c1", algorithm, pair=old_pair, public_fallbacks=new_pair[1])
    c2 = _rsa_service(tmp_path, "c2", algorithm, pair=new_pair, public_fallbacks=old_pair[1])
    c3 = _rsa_service(tmp_path, "c3", algorithm, pair=new_pair)

    # Tokens only: there is no stored value to re-encrypt under RSA.
    for left, right in ((c0, c1), (c1, c2)):
        for writer, reader in ((left, right), (right, left)):
            token = sign_jwt(writer, _claims())
            assert verify_jwt(reader, token)["sub"] == "user"

    # C3 verifies what C2 signed, and rejects what the retired key signed.
    assert verify_jwt(c3, sign_jwt(c2, _claims()))["sub"] == "user"
    with pytest.raises(jwt.InvalidSignatureError):
        verify_jwt(c3, sign_jwt(c0, _claims()))
