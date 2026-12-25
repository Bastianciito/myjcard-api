from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from time import monotonic

type Clock = Callable[[], datetime]


def utc_now() -> datetime:
    return datetime.now(UTC)


def steady_clock() -> Clock:
    started_at, start = utc_now(), monotonic()
    return lambda: started_at + timedelta(seconds=monotonic() - start)
