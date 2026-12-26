from sqlalchemy import func, select, true
from sqlalchemy.ext.asyncio import AsyncSession


async def limit_next_statements(session: AsyncSession, milliseconds: int) -> None:
    await session.execute(select(func.set_config("statement_timeout", str(milliseconds), true())))
