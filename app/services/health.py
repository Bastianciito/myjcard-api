from sqlalchemy.ext.asyncio import AsyncEngine

from app.infra.db.health import database_is_reachable


async def is_ready(engine: AsyncEngine) -> bool:
    return await database_is_reachable(engine)
