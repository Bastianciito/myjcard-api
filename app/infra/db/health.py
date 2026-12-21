import asyncio

import structlog
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

PING_TIMEOUT_SECONDS = 3.0

logger = structlog.get_logger()


async def database_is_reachable(
    engine: AsyncEngine, timeout_seconds: float = PING_TIMEOUT_SECONDS
) -> bool:
    try:
        async with asyncio.timeout(timeout_seconds), engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
    except (OSError, SQLAlchemyError, TimeoutError) as error:
        logger.warning("health.database_unreachable", error=type(error).__name__)
        return False
    return True
