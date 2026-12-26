from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.infra.db.models import UserRow


async def lock_owner(session: AsyncSession, user_id: UUID) -> None:
    query = select(UserRow.id).where(UserRow.id == user_id)
    await session.execute(query.with_for_update(key_share=True))
