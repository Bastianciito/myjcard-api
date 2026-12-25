from collections import deque
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from math import ceil

FAILURES_BEFORE_WAITING = 5
FIRST_WAIT = timedelta(minutes=1)
LONGEST_WAIT = timedelta(minutes=15)
FAILURES_FORGOTTEN_AFTER = timedelta(hours=24)
MAX_NETWORKS = 10_000
MAX_CHECKS_IN_PROGRESS = 9
CHECKS_PER_WINDOW = 30
CHECKS_OF_UNKNOWN_NETWORKS = 20
CHECK_WINDOW = timedelta(minutes=1)
KNOWN_NETWORK_AGE = timedelta(days=180)
BUSY_WAIT = timedelta(seconds=1)


class LoginRefused(Exception):  # noqa: N818
    def __init__(self, wait: timedelta) -> None:
        super().__init__("too many login attempts")
        self.retry_after = max(1, ceil(wait.total_seconds()))


@dataclass(frozen=True, slots=True)
class Failures:
    count: int
    last: datetime

    def waits_until(self) -> datetime:
        extra = self.count - FAILURES_BEFORE_WAITING
        if extra < 0:
            return self.last
        doublings = min(extra, LONGEST_WAIT // FIRST_WAIT)
        return self.last + min(FIRST_WAIT * (1 << doublings), LONGEST_WAIT)


@dataclass(slots=True)
class LoginGuard:
    max_networks: int = MAX_NETWORKS
    _failures: dict[str, Failures] = field(default_factory=dict)
    _known: dict[str, datetime] = field(default_factory=dict)
    _in_progress: set[str] = field(default_factory=set)
    _checks: deque[tuple[datetime, bool]] = field(default_factory=deque)

    def remember(self, networks: Iterable[tuple[str, datetime]]) -> None:
        for network, seen_at in networks:
            self._known[network] = max(seen_at, self._known.get(network, seen_at))

    @contextmanager
    def check(self, network: str, now: datetime) -> Iterator[None]:
        self._refuse_waiting(network, now)
        if network in self._in_progress or len(self._in_progress) >= MAX_CHECKS_IN_PROGRESS:
            raise LoginRefused(BUSY_WAIT)
        self._spend_check(network, now)
        self._in_progress.add(network)
        try:
            yield
        finally:
            self._in_progress.remove(network)

    def failed(self, network: str, now: datetime) -> None:
        previous = self._recent_failures(network, now)
        self._failures.pop(network, None)
        self._failures[network] = Failures(previous + 1, now)
        if len(self._failures) > self.max_networks:
            del self._failures[next(iter(self._failures))]

    def succeeded(self, network: str, now: datetime) -> None:
        self._failures.pop(network, None)
        self._known[network] = now

    def _recent_failures(self, network: str, now: datetime) -> int:
        failures = self._failures.get(network)
        if failures is None or now - failures.last >= FAILURES_FORGOTTEN_AFTER:
            return 0
        return failures.count

    def _refuse_waiting(self, network: str, now: datetime) -> None:
        failures = self._failures.get(network)
        if failures is not None and now < failures.waits_until():
            raise LoginRefused(failures.waits_until() - now)

    def _is_known(self, network: str, now: datetime) -> bool:
        seen_at = self._known.get(network)
        return seen_at is not None and now - seen_at < KNOWN_NETWORK_AGE

    def _spend_check(self, network: str, now: datetime) -> None:
        while self._checks and now - self._checks[0][0] >= CHECK_WINDOW:
            self._checks.popleft()
        known = self._is_known(network, now)
        of_unknown = [at for at, was_known in self._checks if not was_known]
        if len(self._checks) >= CHECKS_PER_WINDOW:
            raise LoginRefused(self._checks[0][0] + CHECK_WINDOW - now)
        if not known and len(of_unknown) >= CHECKS_OF_UNKNOWN_NETWORKS:
            raise LoginRefused(of_unknown[0] + CHECK_WINDOW - now)
        self._checks.append((now, known))
