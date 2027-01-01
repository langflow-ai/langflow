from types import SimpleNamespace

from langflow.services.database.service import DatabaseService
from lfx.services.settings.base import Settings
from sqlalchemy.ext.asyncio import create_async_engine


async def _cache_size(path) -> int:
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    try:
        async with engine.connect() as connection:
            return (await connection.exec_driver_sql("PRAGMA cache_size")).scalar()
    finally:
        await engine.dispose()


async def test_teardown_removes_the_connection_hook(tmp_path):
    """The hook is on every engine in the process, so a stopped service must not go on setting up connections."""
    other = tmp_path / "other.db"
    default = await _cache_size(other)
    settings = Settings.model_construct(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'langflow.db'}",
        config_dir=str(tmp_path),
        sqlite_pragmas={"cache_size": default - 1},
    )
    service = DatabaseService(SimpleNamespace(settings=settings))
    try:
        assert await _cache_size(other) == default - 1
    finally:
        await service.teardown()

    assert await _cache_size(other) == default
    await service.teardown()  # Shutdown can reach the service twice.
