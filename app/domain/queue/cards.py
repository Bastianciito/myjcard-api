from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from uuid import UUID

from app.domain.scheduling import CardState

ONE_DAY = timedelta(days=1)


@dataclass(frozen=True, slots=True, kw_only=True)
class QueueCard:
    card_id: UUID
    deck_id: UUID
    suspended: bool = False
    buried_until: date | None = None

    def is_set_aside(self, today: date) -> bool:
        return self.suspended or (self.buried_until is not None and self.buried_until > today)


@dataclass(frozen=True, slots=True, kw_only=True)
class NewCard(QueueCard):
    new_position: int


@dataclass(frozen=True, slots=True, kw_only=True)
class StudiedCard(QueueCard):
    state: CardState
    due: datetime
    last_review: datetime

    def __post_init__(self) -> None:
        if self.state is CardState.NEW:
            raise ValueError("a studied card cannot be new")
        if self.due.utcoffset() is None or self.last_review.utcoffset() is None:
            raise ValueError("due and last_review must have a time zone")
        object.__setattr__(self, "due", self.due.astimezone(UTC))
        object.__setattr__(self, "last_review", self.last_review.astimezone(UTC))

    @property
    def is_scheduled_in_days(self) -> bool:
        return self.state is CardState.REVIEW or self.due - self.last_review >= ONE_DAY
