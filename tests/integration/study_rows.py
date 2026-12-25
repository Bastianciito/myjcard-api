from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from hashlib import sha256
from uuid import UUID, uuid4

from app.domain.starting_content import STARTING_OPTIONS
from app.infra.db.base import Base
from app.infra.db.study_models import (
    CardRow,
    DeckPresetRow,
    DeckRow,
    FsrsParamSetRow,
    NoteRow,
    NoteTypeFieldRow,
    NoteTypeRow,
    NoteTypeTemplateRow,
    ReviewLogRow,
)
from sqlalchemy import Executable, insert
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

type Violation = tuple[str, str | None]

REVIEWED_AT = datetime(2026, 12, 25, 12, tzinfo=UTC)
STUDIED = {"state": 2, "due": REVIEWED_AT, "last_review": REVIEWED_AT}
CHAIN = (
    DeckPresetRow,
    FsrsParamSetRow,
    DeckRow,
    NoteTypeRow,
    NoteTypeFieldRow,
    NoteTypeTemplateRow,
    NoteRow,
    CardRow,
    ReviewLogRow,
)


def violation_of(error: DBAPIError) -> Violation:
    cause = error.orig.__cause__ if error.orig is not None else None
    return getattr(cause, "sqlstate", ""), getattr(cause, "constraint_name", None)


@dataclass
class StudyRows:
    session: AsyncSession
    user_id: UUID
    ids: dict[type[Base], UUID] = field(default_factory=dict)
    made: Counter[type[Base]] = field(default_factory=Counter)

    async def add_chain(self) -> None:
        for model in CHAIN:
            self.ids[model] = await self.add(model)

    async def add(self, model: type[Base], **changes: object) -> UUID:
        row_id = uuid4()
        values: dict[str, object] = {"id": row_id} | self.valid(model, row_id) | changes
        await self.session.execute(insert(model).values(values))
        return row_id

    async def refusal(self, model: type[Base], **changes: object) -> Violation | None:
        row_id = uuid4()
        values: dict[str, object] = {"id": row_id} | self.valid(model, row_id) | changes
        return await self.violation(insert(model).values(values))

    async def violation(self, statement: Executable) -> Violation | None:
        try:
            async with self.session.begin_nested():
                await self.session.execute(statement)
        except DBAPIError as error:
            return violation_of(error)
        return None

    def valid(self, model: type[Base], row_id: UUID) -> dict[str, object]:
        self.made[model] += 1
        name = f"name {row_id}"
        position = self.made[model] - 1
        examples: dict[type[Base], dict[str, object]] = {
            DeckPresetRow: {
                "user_id": self.user_id,
                "name": name,
                "algorithm": "fsrs",
                "options": dict(STARTING_OPTIONS),
                "desired_retention": 0.9,
            },
            FsrsParamSetRow: {
                "preset_id": self.ids.get(DeckPresetRow),
                "parameters": [0.5] * 21,
                "status": "active",
            },
            DeckRow: {
                "user_id": self.user_id,
                "preset_id": self.ids.get(DeckPresetRow),
                "name": name,
                "path": row_id.hex,
            },
            NoteTypeRow: {"user_id": self.user_id, "name": name, "kind": "standard"},
            NoteTypeFieldRow: {
                "note_type_id": self.ids.get(NoteTypeRow),
                "ord": position,
                "name": name,
            },
            NoteTypeTemplateRow: {
                "note_type_id": self.ids.get(NoteTypeRow),
                "ord": position,
                "name": name,
                "front": "{{Anverso}}",
                "back": "{{FrontSide}}",
            },
            NoteRow: {
                "user_id": self.user_id,
                "note_type_id": self.ids.get(NoteTypeRow),
                "allow_duplicates": False,
                "fields": {str(uuid4()): name},
                "sort_field": name,
                "checksum": sha256(name.encode()).digest(),
            },
            CardRow: {
                "note_id": self.ids.get(NoteRow),
                "deck_id": self.ids.get(DeckRow),
                "template_id": self.ids.get(NoteTypeTemplateRow),
                "ord": position,
                "new_position": position,
            },
            ReviewLogRow: {
                "user_id": self.user_id,
                "card_id": self.ids.get(CardRow),
                "client_review_id": uuid4(),
                "rating": 3,
                "state_before": 0,
                "snapshot_before": {"state": 0},
                "reviewed_at": REVIEWED_AT,
                "duration_ms": 1200,
            },
        }
        return examples[model]
