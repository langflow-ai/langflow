import errno
import os
import stat
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest
from lfx.services.settings.auth import AuthSettings
from lfx.services.settings.utils import generate_rsa_key_pair, keys_not_persisted

SAVED = "saved-" + "a" * 37
OTHER = "other-" + "b" * 37


@pytest.fixture
def key_file(tmp_path) -> Path:
    return tmp_path / "secret_key"


def _start(key_file: Path, **kwargs) -> AuthSettings:
    return AuthSettings(CONFIG_DIR=str(key_file.parent), **kwargs)


def _secret_key(settings: AuthSettings) -> str:
    return settings.SECRET_KEY.get_secret_value()


def test_concurrent_first_starts_agree_on_one_key(tmp_path):
    starts = 8
    for attempt in range(10):
        key_file = tmp_path / str(attempt) / "secret_key"
        key_file.parent.mkdir()
        barrier = Barrier(starts)

        def start(_, key_file=key_file, barrier=barrier):
            barrier.wait()
            return _secret_key(_start(key_file))

        with ThreadPoolExecutor(starts) as pool:
            keys = set(pool.map(start, range(starts)))

        assert keys == {key_file.read_text()}
        assert list(key_file.parent.iterdir()) == [key_file]


def test_start_uses_the_key_another_process_saved_first(key_file, monkeypatch):
    def generate(_):
        key_file.write_text(SAVED)
        return OTHER

    monkeypatch.setattr("lfx.services.settings.auth.secrets.token_urlsafe", generate)

    assert _secret_key(_start(key_file)) == SAVED
    assert key_file.read_text() == SAVED


def test_start_uses_the_private_key_another_process_saved_first(key_file, monkeypatch):
    saved_private_key, saved_public_key = generate_rsa_key_pair()

    def generate():
        key_file.with_name("private_key.pem").write_text(saved_private_key)
        return generate_rsa_key_pair()

    monkeypatch.setattr("lfx.services.settings.auth.generate_rsa_key_pair", generate)

    settings = _start(key_file, ALGORITHM="RS256")

    assert settings.PRIVATE_KEY.get_secret_value() == saved_private_key
    assert saved_public_key == settings.PUBLIC_KEY
    assert key_file.with_name("public_key.pem").read_text() == saved_public_key


@pytest.mark.parametrize("empty_file", [True, False])
@pytest.mark.parametrize("hard_links", [True, False])
def test_first_start_saves_its_key(key_file, monkeypatch, empty_file, hard_links):
    if empty_file:
        key_file.touch()
    if not hard_links:

        def refuse(*_):
            raise OSError(errno.EPERM, os.strerror(errno.EPERM))

        monkeypatch.setattr(Path, "hardlink_to", refuse)

    key = _secret_key(_start(key_file))

    assert key
    assert key_file.read_text() == key
    assert list(key_file.parent.iterdir()) == [key_file]


def test_provided_key_that_is_already_saved_is_not_rewritten(key_file, monkeypatch):
    key_file.write_text(SAVED)
    key_file.chmod(0o644)
    os.utime(key_file, ns=(0, 0))
    monkeypatch.setenv("LANGFLOW_SECRET_KEY", SAVED)

    assert _secret_key(_start(key_file)) == SAVED

    assert key_file.stat().st_mtime_ns == 0
    if os.name != "nt":
        assert stat.S_IMODE(key_file.stat().st_mode) == 0o600


def test_keys_not_persisted_creates_no_key_files(key_file):
    with keys_not_persisted():
        settings = _start(key_file, ALGORITHM="RS256")

    assert _secret_key(settings)
    assert settings.PRIVATE_KEY.get_secret_value()
    assert list(key_file.parent.iterdir()) == []
