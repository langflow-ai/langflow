"""End every native session at once by giving each user a new random ``session_version``."""

from __future__ import annotations

import secrets
from typing import TYPE_CHECKING

from sqlalchemy import column, select, table, update

if TYPE_CHECKING:
    from sqlalchemy.engine import Engine

_USER = table("user", column("id"), column("session_version"))


def sign_out_all(engine: Engine) -> int:
    """Set every user's ``session_version`` to its own fresh random value in one transaction.

    This is the change a password change makes for one user. Tokens carry the value they were issued with, so
    every access and refresh token, including one forged without the claim, stops working on every process.
    Returns the number of users updated. The new values are never returned or logged.
    """
    with engine.begin() as conn:
        user_ids = [row[0] for row in conn.execute(select(_USER.c.id))]
        for user_id in user_ids:
            conn.execute(update(_USER).where(_USER.c.id == user_id).values(session_version=secrets.token_urlsafe(32)))
    return len(user_ids)
