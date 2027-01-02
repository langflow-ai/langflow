import errno
import os
import stat

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import load_pem_private_key, load_pem_public_key
from lfx.services.settings.auth import AuthSettings
from lfx.services.settings.utils import keys_not_persisted
from pydantic import SecretStr

skip_as_root = pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root can write read-only files")
skip_on_windows = pytest.mark.skipif(os.name == "nt", reason="Windows has no group or other permission bits")


def _new_private_key() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()


def _public_key_of(private_key_pem: str):
    return load_pem_private_key(private_key_pem.encode(), password=None).public_key()


def _public_pem(private_key_pem: str, public_format=serialization.PublicFormat.SubjectPublicKeyInfo) -> str:
    return _public_key_of(private_key_pem).public_bytes(serialization.Encoding.PEM, public_format).decode()


def _assert_tokens_verify(settings: AuthSettings) -> None:
    token = jwt.encode({"sub": "user"}, settings.PRIVATE_KEY.get_secret_value(), algorithm="RS256")
    assert jwt.decode(token, settings.PUBLIC_KEY, algorithms=["RS256"])["sub"] == "user"


def _key_files(config_dir) -> list:
    return [config_dir / "private_key.pem", config_dir / "public_key.pem"]


def _rerun_validators(settings: AuthSettings) -> None:
    settings.SUPERUSER = "x"


def _mode(path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_replaced_private_key_file_keeps_tokens_verifying(tmp_path):
    AuthSettings(CONFIG_DIR=str(tmp_path), ALGORITHM="RS256")
    new_private_key = _new_private_key()
    (tmp_path / "private_key.pem").write_text(new_private_key)

    settings = AuthSettings(CONFIG_DIR=str(tmp_path), ALGORITHM="RS256")

    assert settings.PRIVATE_KEY.get_secret_value() == new_private_key
    _assert_tokens_verify(settings)
    assert load_pem_public_key((tmp_path / "public_key.pem").read_bytes()) == _public_key_of(new_private_key)


@skip_as_root
def test_read_only_key_files_are_not_rewritten(tmp_path):
    AuthSettings(CONFIG_DIR=str(tmp_path), ALGORITHM="RS256")
    contents = [path.read_bytes() for path in _key_files(tmp_path)]
    for path in _key_files(tmp_path):
        path.chmod(0o444)

    settings = AuthSettings(CONFIG_DIR=str(tmp_path), ALGORITHM="RS256")
    _rerun_validators(settings)

    assert [path.read_bytes() for path in _key_files(tmp_path)] == contents
    _assert_tokens_verify(settings)


@skip_as_root
def test_stale_read_only_public_key_file_does_not_block_startup(tmp_path):
    AuthSettings(CONFIG_DIR=str(tmp_path), ALGORITHM="RS256")
    (tmp_path / "private_key.pem").write_text(_new_private_key())
    contents = [path.read_bytes() for path in _key_files(tmp_path)]
    for path in _key_files(tmp_path):
        path.chmod(0o444)

    settings = AuthSettings(CONFIG_DIR=str(tmp_path), ALGORITHM="RS256")
    _rerun_validators(settings)

    assert [path.read_bytes() for path in _key_files(tmp_path)] == contents
    _assert_tokens_verify(settings)


@skip_as_root
def test_unreadable_public_key_file_does_not_block_startup(tmp_path):
    AuthSettings(CONFIG_DIR=str(tmp_path), ALGORITHM="RS256")
    (tmp_path / "public_key.pem").chmod(0o000)

    settings = AuthSettings(CONFIG_DIR=str(tmp_path), ALGORITHM="RS256")
    _rerun_validators(settings)

    _assert_tokens_verify(settings)


@skip_as_root
@pytest.mark.parametrize(
    "reformat",
    [lambda pem: pem.rstrip("\n"), lambda pem: pem.replace("\n", "\r\n")],
    ids=["no-trailing-newline", "crlf"],
)
def test_private_key_setting_that_matches_a_read_only_file_starts(tmp_path, monkeypatch, reformat):
    private_key = _new_private_key()
    key_file = tmp_path / "private_key.pem"
    key_file.write_text(private_key)
    key_file.chmod(0o444)
    monkeypatch.setenv("LANGFLOW_PRIVATE_KEY", reformat(private_key))

    settings = AuthSettings(CONFIG_DIR=str(tmp_path), ALGORITHM="RS256")
    _rerun_validators(settings)

    assert key_file.read_text() == private_key
    _assert_tokens_verify(settings)


@pytest.mark.parametrize(
    "public_key_text",
    [
        pytest.param(lambda private_key: _public_pem(private_key, serialization.PublicFormat.PKCS1), id="same-key"),
        pytest.param(lambda _: _public_pem(_new_private_key()), id="other-key"),
        pytest.param(lambda _: "not a key", id="not-a-key"),
    ],
)
def test_configured_public_key_never_replaces_the_derived_one(tmp_path, public_key_text):
    private_key = _new_private_key()

    settings = AuthSettings(
        CONFIG_DIR=str(tmp_path),
        ALGORITHM="RS256",
        PRIVATE_KEY=SecretStr(private_key),
        PUBLIC_KEY=public_key_text(private_key),
    )

    assert load_pem_public_key(settings.PUBLIC_KEY.encode()) == _public_key_of(private_key)
    _assert_tokens_verify(settings)


def test_keys_not_persisted_derives_public_key_and_leaves_files(tmp_path):
    AuthSettings(CONFIG_DIR=str(tmp_path), ALGORITHM="RS256")
    new_private_key = _new_private_key()
    (tmp_path / "private_key.pem").write_text(new_private_key)
    contents = [path.read_bytes() for path in _key_files(tmp_path)]

    with keys_not_persisted():
        settings = AuthSettings(CONFIG_DIR=str(tmp_path), ALGORITHM="RS256")

    assert load_pem_public_key(settings.PUBLIC_KEY.encode()) == _public_key_of(new_private_key)
    assert [path.read_bytes() for path in _key_files(tmp_path)] == contents


@skip_as_root
def test_keys_not_persisted_starts_with_a_private_key_setting_and_unreadable_key_files(tmp_path, monkeypatch):
    private_key = _new_private_key()
    monkeypatch.setenv("LANGFLOW_PRIVATE_KEY", private_key)
    AuthSettings(CONFIG_DIR=str(tmp_path), ALGORITHM="RS256")
    for path in _key_files(tmp_path):
        path.chmod(0o000)

    with keys_not_persisted():
        settings = AuthSettings(CONFIG_DIR=str(tmp_path), ALGORITHM="RS256")

    assert settings.PRIVATE_KEY.get_secret_value() == private_key
    _assert_tokens_verify(settings)


@skip_on_windows
def test_loose_private_key_file_is_restricted_without_a_rewrite(tmp_path):
    AuthSettings(CONFIG_DIR=str(tmp_path), ALGORITHM="RS256")
    key_file = tmp_path / "private_key.pem"
    key_file.chmod(0o644)
    contents, modified = key_file.read_bytes(), key_file.stat().st_mtime_ns

    settings = AuthSettings(CONFIG_DIR=str(tmp_path), ALGORITHM="RS256")
    _rerun_validators(settings)

    assert _mode(key_file) == 0o600
    assert (key_file.read_bytes(), key_file.stat().st_mtime_ns) == (contents, modified)
    _assert_tokens_verify(settings)


@skip_on_windows
def test_owner_only_private_key_file_keeps_its_mode(tmp_path):
    AuthSettings(CONFIG_DIR=str(tmp_path), ALGORITHM="RS256")
    key_file = tmp_path / "private_key.pem"
    key_file.chmod(0o400)

    settings = AuthSettings(CONFIG_DIR=str(tmp_path), ALGORITHM="RS256")
    _rerun_validators(settings)

    assert _mode(key_file) == 0o400
    _assert_tokens_verify(settings)


def test_private_key_file_that_cannot_be_restricted_does_not_block_startup(tmp_path, monkeypatch):
    AuthSettings(CONFIG_DIR=str(tmp_path), ALGORITHM="RS256")
    (tmp_path / "private_key.pem").chmod(0o644)
    calls = []

    def read_only_mount(path):
        calls.append(path)
        raise OSError(errno.EROFS, "Read-only file system")

    monkeypatch.setattr("lfx.services.settings.utils.set_secure_permissions", read_only_mount)

    settings = AuthSettings(CONFIG_DIR=str(tmp_path), ALGORITHM="RS256")
    _rerun_validators(settings)

    assert calls
    _assert_tokens_verify(settings)


@skip_on_windows
def test_keys_not_persisted_leaves_private_key_permissions(tmp_path):
    AuthSettings(CONFIG_DIR=str(tmp_path), ALGORITHM="RS256")
    key_file = tmp_path / "private_key.pem"
    key_file.chmod(0o644)

    with keys_not_persisted():
        AuthSettings(CONFIG_DIR=str(tmp_path), ALGORITHM="RS256")

    assert _mode(key_file) == 0o644
