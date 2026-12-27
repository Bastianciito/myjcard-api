import math
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import blake2b

import fsrs
from fsrs.scheduler import DEFAULT_PARAMETERS, FUZZ_RANGES

from app.domain.scheduling.model import (
    CardSchedState,
    CardState,
    MissingMemoryError,
    PresetConfig,
    Rating,
    ReviewOutcome,
)

DAY = timedelta(days=1)
SHORTEST_FUZZED_DAYS = 2.5
UNUSED_CARD_ID = 0
MAX_STABILITY_DAYS = 100_000_000.0


class FsrsScheduler:
    def review(
        self, state: CardSchedState, rating: Rating, now: datetime, cfg: PresetConfig
    ) -> ReviewOutcome:
        return review_all(state, now, cfg)[rating]

    def preview(
        self, state: CardSchedState, now: datetime, cfg: PresetConfig
    ) -> dict[Rating, timedelta]:
        return {rating: outcome.interval for rating, outcome in review_all(state, now, cfg).items()}


def review_all(
    state: CardSchedState, now: datetime, cfg: PresetConfig
) -> dict[Rating, ReviewOutcome]:
    if now.utcoffset() is None:
        raise ValueError("now must have a time zone")
    reviewed_at = now.astimezone(UTC)
    library = library_scheduler(cfg)
    card = library_card(state, reviewed_at)
    fraction = fuzz_fraction(state)
    outcomes: dict[Rating, ReviewOutcome] = {}
    shortest = timedelta(0)
    for rating in Rating:
        reviewed, _ = library.review_card(card, fsrs.Rating(rating), reviewed_at)
        interval = reviewed.due - reviewed_at
        if reviewed.state is fsrs.State.Review:
            if cfg.enable_fuzz:
                interval = DAY * fuzzed_days(interval.days, fraction, cfg.maximum_interval)
            shortest = whole_days(shortest)
        shortest = min(max(interval, shortest), DAY * cfg.maximum_interval)
        outcomes[rating] = outcome_of(state, rating, reviewed, reviewed_at, shortest)
    return outcomes


def library_scheduler(cfg: PresetConfig) -> fsrs.Scheduler:
    longest = DAY * cfg.maximum_interval
    return fsrs.Scheduler(
        parameters=DEFAULT_PARAMETERS if cfg.fsrs_params is None else cfg.fsrs_params,
        desired_retention=cfg.desired_retention,
        learning_steps=[min(step, longest) for step in cfg.learning_steps],
        relearning_steps=[min(step, longest) for step in cfg.relearning_steps],
        maximum_interval=cfg.maximum_interval,
        enable_fuzzing=False,
    )


def library_card(state: CardSchedState, now: datetime) -> fsrs.Card:
    memory = (state.stability, state.difficulty)
    not_started = state.state is CardState.LEARNING and memory == (None, None)
    if state.state is CardState.NEW or not_started:
        return fsrs.Card(card_id=UNUSED_CARD_ID, step=state.step, due=now)
    if None in (*memory, state.last_review):
        raise MissingMemoryError("a studied card needs stability, difficulty and last_review")
    return fsrs.Card(
        card_id=UNUSED_CARD_ID,
        state=fsrs.State(state.state),
        step=state.step,
        stability=capped(state.stability),
        difficulty=state.difficulty,
        due=now,
        last_review=state.last_review,
    )


def outcome_of(
    before: CardSchedState,
    rating: Rating,
    reviewed: fsrs.Card,
    now: datetime,
    interval: timedelta,
) -> ReviewOutcome:
    lapsed = before.state is CardState.REVIEW and rating is Rating.AGAIN
    after = replace(
        before,
        state=CardState(reviewed.state),
        step=reviewed.step,
        stability=capped(reviewed.stability),
        difficulty=reviewed.difficulty,
        interval_days=interval.days,
        reps=before.reps + 1,
        lapses=before.lapses + lapsed,
        last_review=now,
    )
    return ReviewOutcome(state=after, due=now + interval, interval=interval)


def capped(stability: float | None) -> float | None:
    return None if stability is None else min(stability, MAX_STABILITY_DAYS)


def whole_days(interval: timedelta) -> timedelta:
    return DAY * math.ceil(interval / DAY)


def fuzz_fraction(state: CardSchedState) -> float:
    digest = blake2b(f"{state.fuzz_seed}:{state.reps}".encode(), digest_size=8).digest()
    return (int.from_bytes(digest) >> 11) / 2**53


def fuzzed_days(days: int, fraction: float, maximum: int) -> int:
    if days < SHORTEST_FUZZED_DAYS:
        return days
    spread = 1.0 + sum(
        band["factor"] * max(min(days, band["end"]) - band["start"], 0.0) for band in FUZZ_RANGES
    )
    longest = min(round(days + spread), maximum)
    shortest = min(max(2, round(days - spread)), longest)
    return min(math.floor(fraction * (longest - shortest + 1) + shortest), maximum)
