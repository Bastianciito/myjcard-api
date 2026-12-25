from datetime import UTC, datetime, timedelta

import pytest
from app.domain.auth.login_guard import LoginGuard, LoginRefused

START = datetime(2026, 12, 25, 12, tzinfo=UTC)
SECOND = timedelta(seconds=1)
MINUTE = timedelta(minutes=1)
HOUR = timedelta(hours=1)


def fail(guard: LoginGuard, network: str, now: datetime) -> None:
    with guard.check(network, now):
        guard.failed(network, now)


def wait(guard: LoginGuard, network: str, now: datetime) -> int:
    try:
        with guard.check(network, now):
            return 0
    except LoginRefused as refused:
        return refused.retry_after


def test_ac_wp008_the_fifth_failure_waits_a_minute_and_each_later_one_doubles_it() -> None:
    guard = LoginGuard()
    now = START
    waits = []
    for _ in range(11):
        fail(guard, "a", now)
        waits.append(wait(guard, "a", now))
        now += timedelta(seconds=waits[-1] or 5)

    assert waits == [0, 0, 0, 0, 60, 120, 240, 480, 900, 900, 900]


def test_ac_wp008_a_wait_ends_on_time_and_belongs_to_one_network() -> None:
    guard = LoginGuard()
    for number in range(5):
        fail(guard, "a", START + number * SECOND)
    last = START + 4 * SECOND

    assert wait(guard, "a", last + timedelta(seconds=59.5)) == 1
    assert wait(guard, "b", last) == 0
    assert wait(guard, "a", last + MINUTE) == 0


@pytest.mark.parametrize(("reset", "expected"), [("success", 0), ("day", 0), ("almost a day", 120)])
def test_ac_wp008_a_success_or_a_day_without_failures_clears_the_count(
    reset: str, expected: int
) -> None:
    guard = LoginGuard()
    for number in range(5):
        fail(guard, "a", START + number * SECOND)
    now = START + 4 * SECOND + (24 * HOUR if reset == "day" else 24 * HOUR - SECOND)
    if reset == "success":
        guard.succeeded("a", now)

    fail(guard, "a", now)

    assert wait(guard, "a", now) == expected


def test_ac_wp008_a_full_memory_forgets_the_network_with_the_oldest_failure() -> None:
    guard = LoginGuard(max_networks=2)
    for minute in range(4):
        fail(guard, "a", START + minute * MINUTE)
    fail(guard, "b", START + 4 * MINUTE)
    fail(guard, "a", START + 5 * MINUTE)
    fail(guard, "c", START + 5 * MINUTE)

    assert wait(guard, "a", START + 5 * MINUTE) == 60
    assert set(guard._failures) == {"a", "c"}


def test_ac_wp008_the_memory_holds_ten_thousand_networks() -> None:
    assert LoginGuard().max_networks == 10_000


def test_ac_wp008_only_nine_checks_are_open() -> None:
    guard = LoginGuard()
    checks = [guard.check(str(number), START) for number in range(9)]
    for check in checks:
        check.__enter__()

    assert wait(guard, "new", START) == 1
    checks[0].__exit__(None, None, None)
    assert wait(guard, "new", START) == 0


def test_ac_wp008_a_network_has_one_check_at_a_time() -> None:
    guard = LoginGuard()

    with guard.check("a", START):
        assert wait(guard, "a", START) == 1
        assert wait(guard, "b", START) == 0
    assert wait(guard, "a", START) == 0


def test_ac_wp008_a_check_that_breaks_frees_its_place() -> None:
    guard = LoginGuard()

    with pytest.raises(OSError, match="database"), guard.check("a", START):
        raise OSError("database")

    assert wait(guard, "a", START) == 0


def test_ac_wp008_ten_of_thirty_checks_are_kept_for_known_networks() -> None:
    guard = LoginGuard()
    guard.remember([("home", START - timedelta(days=179))])
    flood = [wait(guard, f"bot {number}", START) for number in range(25)]
    home = [wait(guard, "home", START + 10 * SECOND) for _ in range(11)]

    assert flood == [0] * 20 + [60] * 5
    assert home == [0] * 10 + [50]
    assert wait(guard, "bot", START + 59 * SECOND) == 1
    assert wait(guard, "bot", START + MINUTE) == 0


def test_ac_wp008_known_networks_can_use_every_check() -> None:
    guard = LoginGuard()
    guard.succeeded("home", START)

    assert [wait(guard, "home", START) for _ in range(31)] == [0] * 30 + [60]


def test_ac_wp008_a_network_is_known_for_180_days_after_its_last_success() -> None:
    guard = LoginGuard()
    guard.remember([("old", START - timedelta(days=180)), ("home", START)])
    guard.remember([("home", START - timedelta(days=300))])
    for number in range(20):
        wait(guard, f"bot {number}", START)

    assert wait(guard, "old", START) == 60
    assert wait(guard, "home", START) == 0
