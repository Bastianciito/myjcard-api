from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from app.domain.scheduling import CardSchedState, CardState, PresetConfig, Rating


def test_ac1_states_and_ratings_use_the_stored_numbers() -> None:
    assert {state.name: state.value for state in CardState} == {
        "NEW": 0,
        "LEARNING": 1,
        "REVIEW": 2,
        "RELEARNING": 3,
    }
    assert [(rating.name, rating.value) for rating in Rating] == [
        ("AGAIN", 1),
        ("HARD", 2),
        ("GOOD", 3),
        ("EASY", 4),
    ]


def test_ac1_preset_defaults_are_the_documented_ones() -> None:
    assert PresetConfig() == PresetConfig(
        learning_steps=(timedelta(minutes=1), timedelta(minutes=10)),
        relearning_steps=(timedelta(minutes=10),),
        desired_retention=0.90,
        fsrs_params=None,
        maximum_interval=36_500,
        enable_fuzz=True,
    )


@pytest.mark.parametrize(
    "options",
    [
        {"learning_steps": (timedelta(0),)},
        {"relearning_steps": (timedelta(minutes=10), timedelta(minutes=-1))},
        {"desired_retention": 0.0},
        {"desired_retention": 1.0},
        {"desired_retention": float("nan")},
        {"desired_retention": 1e-40},
        {"maximum_interval": 0},
        {"maximum_interval": 36_501},
    ],
)
def test_ac1_preset_refuses_values_that_cannot_be_scheduled(options: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match=next(iter(options))):
        PresetConfig(**options)


@pytest.mark.parametrize(
    "fields",
    [
        {"state": CardState.NEW, "step": 0},
        {"state": CardState.REVIEW, "step": 0},
        {"state": CardState.LEARNING, "step": None},
        {"state": CardState.RELEARNING, "step": None},
        {"state": CardState.LEARNING, "step": -1},
    ],
)
def test_ac1_step_exists_only_while_learning_or_relearning(fields: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="step"):
        CardSchedState(fuzz_seed=1, **fields)


def test_ac1_last_review_needs_a_time_zone() -> None:
    aware = datetime(2026, 1, 1, tzinfo=UTC)

    assert CardSchedState(fuzz_seed=1, last_review=aware).last_review == aware
    with pytest.raises(ValueError, match="last_review"):
        CardSchedState(fuzz_seed=1, last_review=aware.replace(tzinfo=None))


@pytest.mark.parametrize(
    "memory",
    [
        {"stability": 0.0},
        {"stability": -1.0},
        {"stability": float("inf")},
        {"stability": float("nan")},
        {"difficulty": 0.999},
        {"difficulty": 10.001},
        {"difficulty": float("nan")},
    ],
)
def test_wp108_memory_that_is_not_finite_or_out_of_range_is_refused(
    memory: dict[str, Any],
) -> None:
    with pytest.raises(ValueError, match=next(iter(memory))):
        CardSchedState(fuzz_seed=1, state=CardState.REVIEW, **memory)


def test_wp108_the_limits_of_memory_are_accepted() -> None:
    for stability, difficulty in ((5e-324, 1.0), (1e308, 10.0)):
        CardSchedState(
            fuzz_seed=1, state=CardState.REVIEW, stability=stability, difficulty=difficulty
        )
