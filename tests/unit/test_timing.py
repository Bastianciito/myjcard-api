import time

import pytest

from tests.support.timing import assert_within_cpu_budget

SMALL_BUDGET_SECONDS = 0.05


def _wait_without_cpu(text: str) -> str:
    time.sleep(SMALL_BUDGET_SECONDS * 3)
    return text


def _burn_cpu(text: str) -> str:
    until = time.thread_time() + SMALL_BUDGET_SECONDS * 2
    while time.thread_time() < until:
        pass
    return text


def test_ac_scrub_budget_ignores_time_lost_to_a_busy_runner() -> None:
    result = assert_within_cpu_budget(_wait_without_cpu, "text", budget=SMALL_BUDGET_SECONDS)

    assert result == "text"


def test_ac_scrub_budget_fails_when_the_cpu_budget_is_exceeded() -> None:
    with pytest.raises(AssertionError, match="budget"):
        assert_within_cpu_budget(_burn_cpu, "text", budget=SMALL_BUDGET_SECONDS)
