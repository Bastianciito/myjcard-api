from uuid import UUID

from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.starting_content import (
    STARTING_ALGORITHM,
    STARTING_NOTE_TYPES,
    STARTING_OPTIONS,
    STARTING_PRESET_NAME,
    STARTING_RETENTION,
    StartingNoteType,
)
from app.infra.db.study_models import (
    DeckPresetRow,
    NoteTypeFieldRow,
    NoteTypeRow,
    NoteTypeTemplateRow,
)


async def add_starting_content(session: AsyncSession, user_id: UUID) -> None:
    await session.execute(
        insert(DeckPresetRow).values(
            user_id=user_id,
            name=STARTING_PRESET_NAME,
            algorithm=STARTING_ALGORITHM,
            options=dict(STARTING_OPTIONS),
            desired_retention=STARTING_RETENTION,
            is_default=True,
        )
    )
    for note_type in STARTING_NOTE_TYPES:
        await add_starting_note_type(session, user_id, note_type)


async def add_starting_note_type(
    session: AsyncSession, user_id: UUID, note_type: StartingNoteType
) -> None:
    note_type_id = await session.scalar(
        insert(NoteTypeRow)
        .values(user_id=user_id, name=note_type.name, kind=note_type.kind.value)
        .returning(NoteTypeRow.id)
    )
    await session.execute(
        insert(NoteTypeFieldRow),
        [
            {"note_type_id": note_type_id, "ord": position, "name": name}
            for position, name in enumerate(note_type.fields)
        ],
    )
    await session.execute(
        insert(NoteTypeTemplateRow),
        [
            {
                "note_type_id": note_type_id,
                "ord": position,
                "name": template.name,
                "front": template.front,
                "back": template.back,
            }
            for position, template in enumerate(note_type.templates)
        ],
    )
