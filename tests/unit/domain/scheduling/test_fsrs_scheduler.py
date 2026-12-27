from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from functools import partial
from itertools import pairwise
from typing import Any

import fsrs
import pytest
from app.domain.scheduling import (
    CardSchedState,
    CardState,
    FsrsScheduler,
    MissingMemoryError,
    PresetConfig,
    Rating,
    Scheduler,
)
from app.domain.scheduling.fsrs_scheduler import (
    MAX_STABILITY_DAYS,
    fuzz_fraction,
    fuzzed_days,
)
from fsrs.scheduler import DEFAULT_PARAMETERS
from hypothesis import example, given, settings
from hypothesis import strategies as st

from tests.unit.domain.scheduling.strategies import NOW, card_states, moments, presets

SCHEDULER: Scheduler = FsrsScheduler()
NEW = CardSchedState(fuzz_seed=7)
EXACT = PresetConfig(enable_fuzz=False)
MINUTE = timedelta(minutes=1)
DAY = timedelta(days=1)
MATURE = CardSchedState(
    fuzz_seed=7,
    state=CardState.REVIEW,
    stability=50.0,
    difficulty=5.0,
    interval_days=50,
    reps=6,
    lapses=1,
    last_review=NOW - 50 * DAY,
)


class ForbiddenClock:
    @staticmethod
    def now(_tz: object = None) -> datetime:
        raise AssertionError("the wall clock was read")


def forbidden(*args: object) -> float:
    raise AssertionError("a hidden effect was used")


@pytest.fixture
def no_hidden_effects(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("fsrs.card.datetime", ForbiddenClock)
    monkeypatch.setattr("fsrs.scheduler.datetime", ForbiddenClock)
    monkeypatch.setattr("fsrs.card.time.sleep", forbidden)
    monkeypatch.setattr("fsrs.scheduler.random", forbidden)


def study(
    ratings: Sequence[Rating], cfg: PresetConfig, start: CardSchedState = NEW
) -> list[tuple[CardState, timedelta]]:
    state, now, history = start, NOW, []
    for rating in ratings:
        outcome = SCHEDULER.review(state, rating, now, cfg)
        history.append((outcome.state.state, outcome.interval))
        state, now = outcome.state, outcome.due
    return history


@pytest.mark.usefixtures("no_hidden_effects")
def test_ac1_scheduler_uses_only_its_arguments() -> None:
    for state in (NEW, MATURE):
        first = [SCHEDULER.review(state, rating, NOW, PresetConfig()) for rating in Rating]
        again = [SCHEDULER.review(state, rating, NOW, PresetConfig()) for rating in Rating]
        assert first == again
        assert SCHEDULER.preview(state, NOW, PresetConfig()) == {
            rating: outcome.interval for rating, outcome in zip(Rating, first, strict=True)
        }


def test_ac1_review_returns_state_due_and_interval() -> None:
    outcome = SCHEDULER.review(MATURE, Rating.GOOD, NOW, EXACT)

    assert outcome.due == NOW + outcome.interval
    assert outcome.state.interval_days == outcome.interval.days
    assert outcome.state.last_review == NOW
    assert (outcome.state.reps, outcome.state.lapses) == (7, 1)
    assert outcome.state.fuzz_seed == MATURE.fuzz_seed


def test_ac1_the_ease_of_the_other_algorithm_is_kept() -> None:
    state = replace(MATURE, ease_factor=2350)

    assert SCHEDULER.review(state, Rating.AGAIN, NOW, EXACT).state.ease_factor == 2350


def test_ac1_now_is_converted_to_utc_and_needs_a_time_zone() -> None:
    local = NOW.astimezone(timezone(timedelta(hours=-3)))

    outcome = SCHEDULER.review(NEW, Rating.GOOD, local, EXACT)

    assert outcome == SCHEDULER.review(NEW, Rating.GOOD, NOW, EXACT)
    assert outcome.due.tzinfo is UTC
    with pytest.raises(ValueError, match="now"):
        SCHEDULER.review(NEW, Rating.GOOD, NOW.replace(tzinfo=None), EXACT)


@pytest.mark.parametrize(
    ("rating", "state", "step", "interval"),
    [
        (Rating.AGAIN, CardState.LEARNING, 0, MINUTE),
        (Rating.HARD, CardState.LEARNING, 0, 5.5 * MINUTE),
        (Rating.GOOD, CardState.LEARNING, 1, 10 * MINUTE),
        (Rating.EASY, CardState.REVIEW, None, 8 * DAY),
    ],
)
def test_ac2_a_new_card_starts_in_learning_or_graduates(
    rating: Rating, state: CardState, step: int | None, interval: timedelta
) -> None:
    outcome = SCHEDULER.review(NEW, rating, NOW, EXACT)

    assert (outcome.state.state, outcome.state.step) == (state, step)
    assert outcome.interval == interval
    assert (outcome.state.reps, outcome.state.lapses) == (1, 0)


@pytest.mark.parametrize("rating", Rating)
def test_ac2_a_new_card_without_steps_goes_to_review(rating: Rating) -> None:
    cfg = replace(EXACT, learning_steps=())

    assert SCHEDULER.review(NEW, rating, NOW, cfg).state.state is CardState.REVIEW


def test_ac2_a_new_card_starts_with_fresh_memory() -> None:
    reset = replace(NEW, stability=50.0, difficulty=9.0, last_review=NOW - DAY)

    for rating in Rating:
        assert SCHEDULER.review(reset, rating, NOW, EXACT) == SCHEDULER.review(
            NEW, rating, NOW, EXACT
        )


def test_ac2_transitions_follow_the_state_diagram() -> None:
    ratings = [
        Rating.AGAIN,
        Rating.GOOD,
        Rating.GOOD,
        Rating.GOOD,
        Rating.HARD,
        Rating.EASY,
        Rating.AGAIN,
        Rating.HARD,
        Rating.GOOD,
    ]

    assert [state for state, _ in study(ratings, EXACT)] == [
        CardState.LEARNING,
        CardState.LEARNING,
        CardState.REVIEW,
        CardState.REVIEW,
        CardState.REVIEW,
        CardState.REVIEW,
        CardState.RELEARNING,
        CardState.RELEARNING,
        CardState.REVIEW,
    ]


@pytest.mark.parametrize("relearning_steps", [(), (10 * MINUTE,)])
def test_ac2_only_a_failed_review_counts_as_a_lapse(
    relearning_steps: tuple[timedelta, ...],
) -> None:
    cfg = replace(EXACT, relearning_steps=relearning_steps)
    relearning = replace(MATURE, state=CardState.RELEARNING, step=0)

    def lapses(state: CardSchedState, rating: Rating) -> int:
        return SCHEDULER.review(state, rating, NOW, cfg).state.lapses - state.lapses

    assert [lapses(MATURE, rating) for rating in Rating] == [1, 0, 0, 0]
    assert [lapses(relearning, rating) for rating in Rating] == [0, 0, 0, 0]
    assert [lapses(NEW, rating) for rating in Rating] == [0, 0, 0, 0]


def test_ac2_a_learning_card_without_memory_starts_it() -> None:
    state = replace(NEW, state=CardState.LEARNING, step=1, reps=1, last_review=NOW - MINUTE)

    outcome = SCHEDULER.review(state, Rating.GOOD, NOW, EXACT)

    assert outcome.state.state is CardState.REVIEW
    assert outcome.state.stability == fsrs.Scheduler().parameters[Rating.GOOD - 1]


@pytest.mark.parametrize(
    "state",
    [
        replace(MATURE, stability=None, difficulty=None),
        replace(MATURE, difficulty=None),
        replace(MATURE, last_review=None),
        replace(MATURE, state=CardState.RELEARNING, step=0, stability=None),
        replace(MATURE, state=CardState.LEARNING, step=0, last_review=None),
    ],
)
def test_ac2_a_studied_card_without_its_memory_is_refused(state: CardSchedState) -> None:
    with pytest.raises(MissingMemoryError):
        SCHEDULER.review(state, Rating.GOOD, NOW, EXACT)


def test_ac2_golden_intervals_of_the_default_preset() -> None:
    good = [interval for _, interval in study([Rating.GOOD] * 7, EXACT)]

    assert good == [
        10 * MINUTE,
        2 * DAY,
        11 * DAY,
        46 * DAY,
        163 * DAY,
        498 * DAY,
        1348 * DAY,
    ]


def test_ac2_fsrs_params_of_the_preset_are_used() -> None:
    params = list(fsrs.Scheduler().parameters)
    params[3] = 20.0
    cfg = replace(EXACT, fsrs_params=tuple(params))

    assert SCHEDULER.preview(NEW, NOW, cfg)[Rating.EASY] == 20 * DAY
    with pytest.raises(ValueError, match="21"):
        SCHEDULER.preview(NEW, NOW, replace(EXACT, fsrs_params=(1.0,)))


def test_ac2_a_lower_retention_gives_longer_intervals() -> None:
    relaxed = replace(EXACT, desired_retention=0.8)

    assert (
        SCHEDULER.preview(MATURE, NOW, relaxed)[Rating.GOOD]
        > SCHEDULER.preview(MATURE, NOW, EXACT)[Rating.GOOD]
    )


@given(
    reviews=st.lists(
        st.tuples(st.sampled_from(Rating), st.timedeltas(timedelta(0), 400 * DAY)),
        min_size=1,
        max_size=12,
    )
)
@settings(deadline=None)
def test_ac2_history_matches_the_library(reviews: list[tuple[Rating, timedelta]]) -> None:
    library = fsrs.Scheduler(enable_fuzzing=False)
    card = fsrs.Card(card_id=1, due=NOW)
    state, now = NEW, NOW
    for rating, wait in reviews:
        now += wait
        card, _ = library.review_card(card, fsrs.Rating(rating), now)
        outcome = SCHEDULER.review(state, rating, now, EXACT)
        state = outcome.state
        assert outcome.due == card.due
        assert (state.state.value, state.step) == (card.state.value, card.step)
        assert (state.stability, state.difficulty) == (card.stability, card.difficulty)
        assert state.last_review == card.last_review


@given(state=card_states(), now=moments, cfg=presets())
@example(
    state=NEW,
    now=NOW,
    cfg=PresetConfig(learning_steps=(10 * MINUTE, MINUTE)),
)
@example(state=NEW, now=NOW, cfg=PresetConfig(learning_steps=(DAY,), maximum_interval=2))
@example(state=MATURE, now=NOW, cfg=PresetConfig(relearning_steps=(400 * DAY,)))
@settings(deadline=None, max_examples=500)
def test_ac3_again_hard_good_easy_are_ordered(
    state: CardSchedState, now: datetime, cfg: PresetConfig
) -> None:
    preview = SCHEDULER.preview(state, now, cfg)

    assert list(preview) == list(Rating)
    assert all(shorter <= longer for shorter, longer in pairwise(preview.values()))


@given(state=card_states(), now=moments, cfg=presets(), rating=st.sampled_from(Rating))
@example(
    state=NEW,
    now=NOW,
    cfg=PresetConfig(learning_steps=(timedelta.max,), maximum_interval=1),
    rating=Rating.HARD,
)
@example(
    state=MATURE,
    now=NOW,
    cfg=PresetConfig(relearning_steps=(timedelta.max,), maximum_interval=1),
    rating=Rating.AGAIN,
)
@settings(deadline=None, max_examples=500)
def test_ac3_interval_is_future_and_within_the_maximum(
    state: CardSchedState, now: datetime, cfg: PresetConfig, rating: Rating
) -> None:
    outcome = SCHEDULER.review(state, rating, now, cfg)

    assert timedelta(0) < outcome.interval <= cfg.maximum_interval * DAY
    assert outcome.due == now + outcome.interval
    assert outcome.state.interval_days == outcome.interval.days
    if outcome.state.state is CardState.REVIEW:
        assert outcome.interval % DAY == timedelta(0)


@given(state=card_states(), now=moments, cfg=presets(), rating=st.sampled_from(Rating))
@settings(deadline=None)
def test_ac3_the_button_shows_the_interval_that_is_applied(
    state: CardSchedState, now: datetime, cfg: PresetConfig, rating: Rating
) -> None:
    shown = SCHEDULER.preview(state, now, cfg)[rating]

    assert SCHEDULER.review(state, rating, now, cfg).interval == shown


def test_ac3_a_graduated_interval_is_never_shorter_than_a_lower_button() -> None:
    preview = SCHEDULER.preview(NEW, NOW, replace(EXACT, learning_steps=(2 * DAY,)))

    assert preview == {
        Rating.AGAIN: 2 * DAY,
        Rating.HARD: 3 * DAY,
        Rating.GOOD: 3 * DAY,
        Rating.EASY: 8 * DAY,
    }


@given(
    days=st.integers(1, 40_000),
    maximum=st.integers(1, 36_500),
    fraction=st.floats(0, 1, exclude_max=True),
)
@example(days=2, maximum=36_500, fraction=0.99)
@example(days=3, maximum=36_500, fraction=0.0)
@example(days=3, maximum=36_500, fraction=0.99)
@settings(deadline=None, max_examples=500)
def test_fuzz_is_the_one_of_the_library(days: int, maximum: int, fraction: float) -> None:
    days = min(days, maximum)
    library: Any = fsrs.Scheduler(maximum_interval=maximum)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("fsrs.scheduler.random", lambda: fraction)
        expected = library._get_fuzzed_interval(interval=timedelta(days=days)).days

    assert fuzzed_days(days, fraction, maximum) == expected


def test_fuzz_reaches_both_ends_of_the_range() -> None:
    exact = SCHEDULER.preview(MATURE, NOW, EXACT)[Rating.GOOD].days
    shortest = fuzzed_days(exact, 0.0, EXACT.maximum_interval)
    longest = fuzzed_days(exact, 0.999, EXACT.maximum_interval)

    reached = {
        SCHEDULER.preview(replace(MATURE, fuzz_seed=seed), NOW, PresetConfig())[Rating.GOOD].days
        for seed in range(1_000)
    }

    assert shortest < exact < longest
    assert reached == set(range(shortest, longest + 1))


@pytest.mark.parametrize("maximum", [1, 3, 50, 36_500])
def test_fuzz_review_matches_the_library_within_the_maximum(
    maximum: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    library = fsrs.Scheduler(maximum_interval=maximum)
    cfg = PresetConfig(maximum_interval=maximum)
    card = fsrs.Card(
        card_id=1,
        state=fsrs.State.Review,
        stability=MATURE.stability,
        difficulty=MATURE.difficulty,
        due=NOW,
        last_review=MATURE.last_review,
    )
    for seed in range(100):
        state = replace(MATURE, fuzz_seed=seed)
        monkeypatch.setattr("fsrs.scheduler.random", partial(fuzz_fraction, state))
        for rating in Rating:
            expected, _ = library.review_card(card, fsrs.Rating(rating), NOW)
            assert SCHEDULER.review(state, rating, NOW, cfg).due == expected.due


def test_fuzz_spreads_cards_and_repetitions() -> None:
    def interval(seed: int, reps: int) -> timedelta:
        state = replace(MATURE, fuzz_seed=seed, reps=reps)
        return SCHEDULER.preview(state, NOW, PresetConfig())[Rating.GOOD]

    assert len({interval(seed, 6) for seed in range(50)}) > 5
    assert len({interval(7, reps) for reps in range(50)}) > 5


def test_fuzz_does_not_change_when_the_answer_comes_later() -> None:
    cfg = PresetConfig()

    assert SCHEDULER.preview(MATURE, NOW, cfg) == SCHEDULER.preview(
        MATURE, NOW + timedelta(seconds=30), cfg
    )


def test_fuzz_off_gives_the_exact_interval() -> None:
    intervals = {
        SCHEDULER.preview(replace(MATURE, fuzz_seed=seed), NOW, EXACT)[Rating.GOOD]
        for seed in range(20)
    }

    assert len(intervals) == 1


EXPLOSIVE_PARAMS = (*DEFAULT_PARAMETERS[:17], 2.0, 2.0, 0.0, DEFAULT_PARAMETERS[20])


@pytest.mark.parametrize("rating", [Rating.GOOD, Rating.EASY])
def test_wp108_stability_is_capped_after_many_answers_of_the_same_day(rating: Rating) -> None:
    cfg = PresetConfig(fsrs_params=EXPLOSIVE_PARAMS)
    state = NEW
    for answer in range(400):
        state = SCHEDULER.review(state, rating, NOW + answer * timedelta(seconds=1), cfg).state

    assert state.stability == MAX_STABILITY_DAYS
    for again in Rating:
        outcome = SCHEDULER.review(state, again, NOW + DAY, cfg)
        assert outcome.state.stability is not None
        assert 0 < outcome.state.stability <= MAX_STABILITY_DAYS


@pytest.mark.parametrize("retention", [0.70, 0.99])
def test_wp108_a_stored_stability_over_the_cap_can_still_be_answered(retention: float) -> None:
    stored = replace(MATURE, stability=1e308)
    assert MATURE.last_review is not None

    for elapsed in (timedelta(0), 100 * DAY):
        for outcome_of_rating in Rating:
            outcome = SCHEDULER.review(
                stored,
                outcome_of_rating,
                MATURE.last_review + elapsed,
                PresetConfig(desired_retention=retention),
            )
            assert outcome.state.stability is not None
            assert outcome.state.stability <= MAX_STABILITY_DAYS
            assert outcome.interval <= PresetConfig().maximum_interval * DAY


@pytest.mark.parametrize(("maximum", "expected"), [(2, {2}), (3, {2, 3})])
def test_wp108_fuzz_of_two_and_three_days_through_review(maximum: int, expected: set[int]) -> None:
    cfg = PresetConfig(maximum_interval=maximum)

    reached = {
        SCHEDULER.review(replace(MATURE, fuzz_seed=seed), Rating.GOOD, NOW, cfg).interval.days
        for seed in range(200)
    }

    assert reached == expected


def test_wp108_fixed_fuzz_of_two_and_three_days() -> None:
    assert [fuzzed_days(2, fraction, 36_500) for fraction in (0.0, 0.999)] == [2, 2]
    assert [fuzzed_days(3, fraction, 36_500) for fraction in (0.0, 0.5, 0.999)] == [2, 3, 4]


def test_wp108_an_answer_just_after_a_day_may_differ_from_the_one_shown() -> None:
    state = replace(MATURE, stability=3.0, last_review=NOW - DAY, interval_days=1)
    second = timedelta(seconds=1)

    shown = SCHEDULER.preview(state, NOW - second, EXACT)[Rating.GOOD]
    applied = SCHEDULER.review(state, Rating.GOOD, NOW + second, EXACT).interval

    assert shown != applied
