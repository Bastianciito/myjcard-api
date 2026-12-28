import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import IntEnum

MAX_INTERVAL_DAYS = 36_500
MIN_DESIRED_RETENTION = 0.001
MIN_DIFFICULTY = 1
MAX_DIFFICULTY = 10


class CardState(IntEnum):
    NEW = 0
    LEARNING = 1
    REVIEW = 2
    RELEARNING = 3


class Rating(IntEnum):
    AGAIN = 1
    HARD = 2
    GOOD = 3
    EASY = 4


class MissingMemoryError(ValueError):
    pass


@dataclass(frozen=True, slots=True, kw_only=True)
class CardSchedState:
    fuzz_seed: int
    state: CardState = CardState.NEW
    step: int | None = None
    stability: float | None = None
    difficulty: float | None = None
    ease_factor: int | None = None
    interval_days: int = 0
    reps: int = 0
    lapses: int = 0
    last_review: datetime | None = None

    def __post_init__(self) -> None:
        in_steps = self.state in (CardState.LEARNING, CardState.RELEARNING)
        if in_steps != (self.step is not None):
            raise ValueError("step is required in learning and relearning, and only there")
        if self.step is not None and self.step < 0:
            raise ValueError("step must not be negative")
        if self.stability is not None and not 0 < self.stability < math.inf:
            raise ValueError("stability must be finite and above 0")
        if self.difficulty is not None and not MIN_DIFFICULTY <= self.difficulty <= MAX_DIFFICULTY:
            raise ValueError(f"difficulty must be from {MIN_DIFFICULTY} to {MAX_DIFFICULTY}")
        if self.last_review is not None and self.last_review.utcoffset() is None:
            raise ValueError("last_review must have a time zone")


@dataclass(frozen=True, slots=True, kw_only=True)
class PresetConfig:
    learning_steps: tuple[timedelta, ...] = (timedelta(minutes=1), timedelta(minutes=10))
    relearning_steps: tuple[timedelta, ...] = (timedelta(minutes=10),)
    desired_retention: float = 0.90
    fsrs_params: tuple[float, ...] | None = None
    maximum_interval: int = MAX_INTERVAL_DAYS
    enable_fuzz: bool = True

    def __post_init__(self) -> None:
        for name in ("learning_steps", "relearning_steps"):
            if any(step <= timedelta(0) for step in getattr(self, name)):
                raise ValueError(f"{name} must be longer than zero")
        if not MIN_DESIRED_RETENTION < self.desired_retention < 1:
            raise ValueError(f"desired_retention must be between {MIN_DESIRED_RETENTION} and 1")
        if not 1 <= self.maximum_interval <= MAX_INTERVAL_DAYS:
            raise ValueError(f"maximum_interval must be from 1 to {MAX_INTERVAL_DAYS} days")


@dataclass(frozen=True, slots=True, kw_only=True)
class ReviewOutcome:
    state: CardSchedState
    due: datetime
    interval: timedelta
