"""Reuse cheap bcrypt hashes only when arranging the API fixture's fixed users."""

from collections.abc import Callable

import bcrypt
from langflow.services.auth.service import AuthService
from lfx.services.auth.base import BaseAuthService
from lfx.services.settings.password_hashing import PasswordContext

_PASSWORD_HASH = PasswordContext.hash
_AUTH_PASSWORD_HASH = AuthService.get_password_hash
_FIXTURE_PASSWORDS = frozenset({"testpassword", "test-superuser-password"})
# bcrypt's minimum cost: each fixture login verifies in <1 ms instead of ~180 ms at cost 12.
_FIXTURE_ROUNDS = 4


class FixturePasswords:
    """Hash the fixed fixture passwords once, at bcrypt's minimum cost."""

    def __init__(self) -> None:
        self._hashes: dict[str, str] = {}

    def hash(self, password: str) -> str:
        # Application credentials keep the real cost and a fresh salt.
        if password not in _FIXTURE_PASSWORDS:
            return _PASSWORD_HASH(password)
        if password not in self._hashes:
            salt = bcrypt.gensalt(rounds=_FIXTURE_ROUNDS)
            self._hashes[password] = bcrypt.hashpw(password.encode(), salt).decode("ascii")
        return self._hashes[password]

    def hasher(self, auth: BaseAuthService) -> Callable[[str], str]:
        # Custom auth services and tests replacing the hash implementation must
        # still exercise their own implementation, even after the cache is warm.
        if type(auth) is AuthService and getattr(auth.get_password_hash, "__func__", None) is _AUTH_PASSWORD_HASH:
            context = auth.settings.auth_settings.pwd_context
            if type(context) is PasswordContext and context.hash is _PASSWORD_HASH:
                return self.hash
        return auth.get_password_hash
