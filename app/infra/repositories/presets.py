from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.infra.db.study_models import DeckPresetRow, FsrsParamSetRow
from app.infra.repositories.locks import lock_owner

ACTIVE = "active"
RETIRED = "retired"


class Presets:
    def __init__(self, session: AsyncSession, user_id: UUID) -> None:
        self._session = session
        self._user_id = user_id

    async def get(self, preset_id: UUID, *, lock: bool = False) -> DeckPresetRow | None:
        query = select(DeckPresetRow).where(
            DeckPresetRow.id == preset_id, DeckPresetRow.user_id == self._user_id
        )
        if lock:
            query = query.with_for_update(key_share=True)
        return await self._session.scalar(query)

    async def count_locked(self) -> int:
        await lock_owner(self._session, self._user_id)
        query = select(func.count()).where(DeckPresetRow.user_id == self._user_id)
        return (await self._session.scalars(query)).one()

    async def default_id(self) -> UUID:
        query = select(DeckPresetRow.id).where(
            DeckPresetRow.user_id == self._user_id, DeckPresetRow.is_default
        )
        return (await self._session.scalars(query)).one()

    async def page(self, after: UUID | None, size: int) -> Sequence[DeckPresetRow]:
        query = select(DeckPresetRow).where(DeckPresetRow.user_id == self._user_id)
        if after is not None:
            query = query.where(DeckPresetRow.id > after)
        return (await self._session.scalars(query.order_by(DeckPresetRow.id).limit(size))).all()

    async def active_parameters(self, preset_ids: Sequence[UUID]) -> dict[UUID, list[float]]:
        query = (
            select(DeckPresetRow.id, FsrsParamSetRow.parameters)
            .join(
                FsrsParamSetRow,
                (FsrsParamSetRow.id == DeckPresetRow.active_param_set_id)
                & (FsrsParamSetRow.preset_id == DeckPresetRow.id),
            )
            .where(DeckPresetRow.id.in_(preset_ids), DeckPresetRow.user_id == self._user_id)
        )
        return {row.id: row.parameters for row in await self._session.execute(query)}

    async def add(self, values: dict[str, object]) -> DeckPresetRow:
        query = (
            insert(DeckPresetRow).values(user_id=self._user_id, **values).returning(DeckPresetRow)
        )
        return (await self._session.scalars(query)).one()

    async def activate(self, preset: DeckPresetRow, parameters: list[float] | None) -> None:
        await self._session.execute(
            update(FsrsParamSetRow)
            .where(FsrsParamSetRow.preset_id == preset.id, FsrsParamSetRow.status == ACTIVE)
            .values(status=RETIRED)
        )
        if parameters is None:
            preset.active_param_set_id = None
            return
        preset.active_param_set_id = await self._session.scalar(
            insert(FsrsParamSetRow)
            .values(preset_id=preset.id, parameters=parameters, status=ACTIVE)
            .returning(FsrsParamSetRow.id)
        )

    async def delete(self, preset_id: UUID) -> None:
        await self._session.execute(
            delete(DeckPresetRow).where(
                DeckPresetRow.id == preset_id, DeckPresetRow.user_id == self._user_id
            )
        )
