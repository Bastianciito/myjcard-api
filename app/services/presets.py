from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.preset_rules import MAX_PRESETS, Algorithm
from app.domain.refusals import Precondition, conflict, invalid, not_found
from app.infra.db.study_models import DeckPresetRow
from app.infra.repositories.presets import Presets
from app.services.refusing import refusing

logger = structlog.get_logger()

NAME_TAKEN = {
    "uq_deck_presets_user_id_name": lambda: conflict(
        "preset_name_taken", "Another preset has this name."
    ),
}
IN_USE = {
    "fk_decks_preset_id_deck_presets": lambda: conflict(
        "preset_in_use", "A deck uses this preset."
    ),
}


def preset_not_found() -> Exception:
    return not_found("preset_not_found", "There is no preset with this id.")


@dataclass(frozen=True, slots=True)
class Preset:
    id: UUID
    name: str
    algorithm: str
    desired_retention: float
    options: Mapping[str, object]
    fsrs_params: Sequence[float] | None
    is_default: bool
    version: int
    created_at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class NewPreset:
    name: str
    algorithm: Algorithm
    desired_retention: float
    options: dict[str, object]
    fsrs_params: list[float] | None


@dataclass(frozen=True, slots=True, kw_only=True)
class PresetChanges:
    name: str | None
    algorithm: Algorithm | None
    desired_retention: float | None
    options: dict[str, object]
    changes_fsrs_params: bool
    fsrs_params: list[float] | None


def _check_algorithm(algorithm: Algorithm | None) -> None:
    if algorithm is Algorithm.SM2:
        raise invalid("algorithm_not_available", "SM-2 is not available yet: use fsrs.")


def _described(row: DeckPresetRow, parameters: list[float] | None) -> Preset:
    return Preset(
        row.id,
        row.name,
        row.algorithm,
        row.desired_retention,
        row.options,
        parameters,
        row.is_default,
        row.version,
        row.created_at,
    )


@dataclass(frozen=True, slots=True)
class PresetService:
    sessions: async_sessionmaker[AsyncSession]

    async def page(self, user_id: UUID, after: UUID | None, size: int) -> list[Preset]:
        async with self.sessions() as session:
            presets = Presets(session, user_id)
            rows = await presets.page(after, size)
            parameters = await presets.active_parameters([row.id for row in rows])
        return [_described(row, parameters.get(row.id)) for row in rows]

    async def create(self, user_id: UUID, new: NewPreset) -> Preset:
        _check_algorithm(new.algorithm)
        with refusing(NAME_TAKEN):
            async with self.sessions.begin() as session:
                presets = Presets(session, user_id)
                if await presets.count_locked() >= MAX_PRESETS:
                    raise invalid(
                        "preset_limit_reached", f"A user has at most {MAX_PRESETS} presets."
                    )
                row = await presets.add(
                    {
                        "name": new.name,
                        "algorithm": new.algorithm.value,
                        "desired_retention": new.desired_retention,
                        "options": new.options,
                    }
                )
                if new.fsrs_params is not None:
                    await presets.activate(row, new.fsrs_params)
        logger.info("preset.created")
        return _described(row, new.fsrs_params)

    async def change(
        self, user_id: UUID, preset_id: UUID, expected: Precondition, changes: PresetChanges
    ) -> Preset:
        _check_algorithm(changes.algorithm)
        with refusing(NAME_TAKEN):
            async with self.sessions.begin() as session:
                presets = Presets(session, user_id)
                row = await presets.get(preset_id, lock=True)
                if row is None:
                    raise preset_not_found()
                expected.check(row.version)
                active = (await presets.active_parameters([row.id])).get(row.id)
                if changes.name is not None:
                    row.name = changes.name
                if changes.desired_retention is not None:
                    row.desired_retention = changes.desired_retention
                row.options = {**row.options, **changes.options}
                if changes.changes_fsrs_params and changes.fsrs_params != active:
                    active = changes.fsrs_params
                    await presets.activate(row, active)
                row.version += 1
        logger.info("preset.changed")
        return _described(row, active)

    async def delete(self, user_id: UUID, preset_id: UUID) -> None:
        with refusing(IN_USE):
            async with self.sessions.begin() as session:
                presets = Presets(session, user_id)
                row = await presets.get(preset_id, lock=True)
                if row is None:
                    raise preset_not_found()
                if row.is_default:
                    raise conflict("default_preset", "The default preset cannot be deleted.")
                await presets.activate(row, None)
                await session.flush()
                await presets.delete(preset_id)
        logger.info("preset.deleted")
