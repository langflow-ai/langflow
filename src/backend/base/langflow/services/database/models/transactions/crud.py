from uuid import UUID

from lfx.log.logger import logger
from sqlalchemy import inspect
from sqlmodel import col, delete, select
from sqlmodel.ext.asyncio.session import AsyncSession

from langflow.services.database.models.transactions.model import (
    TransactionBase,
    TransactionLogsResponse,
    TransactionReadResponse,
    TransactionTable,
)
from langflow.services.deps import get_settings_service


async def get_transactions_by_flow_id(
    db: AsyncSession, flow_id: UUID, limit: int | None = 1000
) -> list[TransactionTable]:
    stmt = (
        select(TransactionTable)
        .where(TransactionTable.flow_id == flow_id)
        .order_by(col(TransactionTable.timestamp))
        .limit(limit)
    )

    transactions = await db.exec(stmt)
    return list(transactions)


async def log_transaction(db: AsyncSession, transaction: TransactionBase) -> TransactionTable | None:
    """Log a transaction and maintain a maximum number of transactions in the database.

    This function logs a new transaction into the database and ensures that the flow keeps at most
    ``max_transactions_to_keep`` transactions, ordered by timestamp and then ID, newest first.
    A negative setting keeps every transaction, and zero keeps none, so nothing is logged.

    Args:
        db: Database session
        transaction: Transaction data to log

    Returns:
        The created TransactionTable entry if retained, otherwise None

    Raises:
        IntegrityError: If there is a database integrity error
    """
    if not transaction.flow_id:
        await logger.adebug("Transaction flow_id is None")
        return None
    try:
        max_entries = get_settings_service().settings.max_transactions_to_keep
        table = None
        if max_entries != 0:
            table = TransactionTable(**transaction.model_dump())
            db.add(table)
        if max_entries >= 0:
            if table is not None:
                await db.flush()
            delete_older = delete(TransactionTable).where(
                TransactionTable.flow_id == transaction.flow_id,
                col(TransactionTable.id).in_(
                    select(TransactionTable.id)
                    .where(TransactionTable.flow_id == transaction.flow_id)
                    .order_by(col(TransactionTable.timestamp).desc(), col(TransactionTable.id).desc())
                    .offset(max_entries)
                ),
            )
            await db.exec(delete_older.execution_options(synchronize_session="fetch"))
            if table is not None and inspect(table).deleted:
                table = None
        await db.commit()

    except Exception:
        await db.rollback()
        raise
    return table


def transform_transaction_table(
    transaction: list[TransactionTable] | TransactionTable,
) -> list[TransactionReadResponse] | TransactionReadResponse:
    if isinstance(transaction, list):
        return [TransactionReadResponse.model_validate(t, from_attributes=True) for t in transaction]
    return TransactionReadResponse.model_validate(transaction, from_attributes=True)


def transform_transaction_table_for_logs(
    transaction: list[TransactionTable] | TransactionTable,
) -> list[TransactionLogsResponse] | TransactionLogsResponse:
    """Transform transaction data for logs view, excluding error and flow_id."""
    if isinstance(transaction, list):
        return [TransactionLogsResponse.model_validate(t, from_attributes=True) for t in transaction]
    return TransactionLogsResponse.model_validate(transaction, from_attributes=True)
