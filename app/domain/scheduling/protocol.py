from datetime import datetime, timedelta
from typing import Protocol

from app.domain.scheduling.model import CardSchedState, PresetConfig, Rating, ReviewOutcome


class Scheduler(Protocol):
    def review(
        self, state: CardSchedState, rating: Rating, now: datetime, cfg: PresetConfig
    ) -> ReviewOutcome: ...

    def preview(
        self, state: CardSchedState, now: datetime, cfg: PresetConfig
    ) -> dict[Rating, timedelta]: ...
