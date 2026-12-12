"""PostgreSQL's transaction-local permission to delete retained history."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import text

if TYPE_CHECKING:
    from sqlalchemy.sql import Executable
    from sqlmodel.ext.asyncio.session import AsyncSession

MAINTENANCE_SETTING = "langflow.flow_history_maintenance"


async def delete_history_rows_postgres(session: AsyncSession, statement: Executable) -> int:
    """Use the append-only trigger's maintenance setting for this statement only."""
    await session.exec(text(f"SET LOCAL {MAINTENANCE_SETTING} = 'on'"))
    try:
        result = await session.exec(statement)
    finally:
        await session.exec(text(f"SET LOCAL {MAINTENANCE_SETTING} = 'off'"))
    return result.rowcount
