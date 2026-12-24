from datetime import UTC, date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, available_timezones

import pytest
from app.domain.queue import logical_day
from hypothesis import example, given, settings
from hypothesis import strategies as st

SECOND = timedelta(seconds=1)
HOUR = timedelta(hours=1)
SANTIAGO = "America/Santiago"
NEW_YORK = "America/New_York"
MADRID = "Europe/Madrid"
KOLKATA = "Asia/Kolkata"
LORD_HOWE = "Australia/Lord_Howe"
ADELAIDE = "Australia/Adelaide"
TROLL = "Antarctica/Troll"
ST_JOHNS = "America/St_Johns"
APIA = "Pacific/Apia"

zones = st.sampled_from(sorted(available_timezones() - {"localtime"})).map(ZoneInfo)
hours = st.integers(0, 23)
moments = st.datetimes(
    min_value=datetime(1975, 1, 1),  # noqa: DTZ001
    max_value=datetime(2100, 1, 1),  # noqa: DTZ001
    timezones=st.just(UTC),
)


def utc(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


@pytest.mark.parametrize(
    ("zone", "before", "start"),
    [
        (SANTIAGO, "2026-12-23", "2026-12-24T07:00"),
        (MADRID, "2026-12-23", "2026-12-24T03:00"),
        (KOLKATA, "2026-12-23", "2026-12-23T22:30"),
        ("Asia/Kathmandu", "2026-12-23", "2026-12-23T22:15"),
        ("Pacific/Kiritimati", "2026-12-23", "2026-12-23T14:00"),
        ("Pacific/Pago_Pago", "2026-12-23", "2026-12-24T15:00"),
        ("UTC", "2026-12-23", "2026-12-24T04:00"),
    ],
)
def test_day_cut_changes_the_day_at_the_start_hour_of_the_user(
    zone: str, before: str, start: str
) -> None:
    cut = utc(start)

    assert logical_day(cut - SECOND, ZoneInfo(zone), 4).date == date.fromisoformat(before)
    assert logical_day(cut, ZoneInfo(zone), 4).date == date(2026, 12, 24)
    assert logical_day(cut, ZoneInfo(zone), 4).start == cut
    assert logical_day(cut - SECOND, ZoneInfo(zone), 4).end == cut


@pytest.mark.parametrize("hour", range(24))
def test_day_cut_accepts_every_hour_of_the_day(hour: int) -> None:
    day = logical_day(utc("2026-06-15T23:30"), UTC, hour)

    assert day.start == datetime(2026, 6, 15, hour, tzinfo=UTC)
    assert day.end == day.start + 24 * HOUR


@pytest.mark.parametrize("hour", [-1, 24])
def test_day_cut_refuses_an_hour_outside_the_day(hour: int) -> None:
    with pytest.raises(ValueError, match="day_start_hour"):
        logical_day(utc("2026-06-15T12:00"), UTC, hour)


def test_day_cut_refuses_a_moment_without_time_zone() -> None:
    with pytest.raises(ValueError, match="now"):
        logical_day(datetime(2026, 6, 15), UTC, 4)  # noqa: DTZ001


def test_day_cut_does_not_depend_on_the_zone_of_the_given_moment() -> None:
    moment = utc("2026-12-24T06:59")
    zone = ZoneInfo(SANTIAGO)
    expected = logical_day(moment, zone, 4)

    for other in (zone, ZoneInfo(KOLKATA), timezone(timedelta(hours=-11))):
        assert logical_day(moment.astimezone(other), zone, 4) == expected
    assert (expected.start.tzinfo, expected.end.tzinfo) == (UTC, UTC)


@pytest.mark.parametrize(
    ("zone", "day", "length"),
    [
        (SANTIAGO, "2026-04-04", 25 * HOUR),
        (SANTIAGO, "2026-09-05", 23 * HOUR),
        (NEW_YORK, "2026-03-07", 23 * HOUR),
        (NEW_YORK, "2026-10-31", 25 * HOUR),
        (MADRID, "2026-03-28", 23 * HOUR),
        (MADRID, "2026-10-24", 25 * HOUR),
        (ADELAIDE, "2026-04-04", 25 * HOUR),
        (ADELAIDE, "2026-10-03", 23 * HOUR),
        (LORD_HOWE, "2026-04-04", 24.5 * HOUR),
        (LORD_HOWE, "2026-10-03", 23.5 * HOUR),
        (TROLL, "2026-03-28", 22 * HOUR),
        (TROLL, "2026-10-24", 26 * HOUR),
        (KOLKATA, "2026-03-28", 24 * HOUR),
    ],
)
def test_dst_makes_the_day_shorter_or_longer(zone: str, day: str, length: timedelta) -> None:
    local = ZoneInfo(zone)
    noon = datetime.combine(date.fromisoformat(day), time(12), tzinfo=local)
    result = logical_day(noon, local, 4)

    assert result.date == date.fromisoformat(day)
    assert result.end - result.start == length
    assert result.start.astimezone(local).time() == time(4)
    assert result.end.astimezone(local).time() == time(4)


@pytest.mark.parametrize(
    ("zone", "hour", "day", "start", "wall"),
    [
        (SANTIAGO, 0, "2026-09-06", "2026-09-06T04:00", "01:00"),
        (NEW_YORK, 2, "2026-03-08", "2026-03-08T07:00", "03:00"),
        (MADRID, 2, "2026-03-29", "2026-03-29T01:00", "03:00"),
        (LORD_HOWE, 2, "2026-10-04", "2026-10-03T15:30", "02:30"),
        (TROLL, 1, "2026-03-29", "2026-03-29T01:00", "03:00"),
        (TROLL, 2, "2026-03-29", "2026-03-29T01:00", "03:00"),
        (ST_JOHNS, 1, "2011-03-13", "2011-03-13T03:31", "01:01"),
    ],
)
def test_dst_start_hour_that_is_skipped_begins_the_day_right_after_the_jump(
    zone: str, hour: int, day: str, start: str, wall: str
) -> None:
    local = ZoneInfo(zone)
    cut = utc(start)
    result = logical_day(cut, local, hour)

    assert result.date == date.fromisoformat(day)
    assert result.start == cut
    assert result.start.astimezone(local).time() == time.fromisoformat(wall)
    assert logical_day(cut - SECOND, local, hour).end == cut


@pytest.mark.parametrize(
    ("zone", "hour", "day", "start", "repeated"),
    [
        (NEW_YORK, 1, "2026-11-01", "2026-11-01T05:00", "2026-11-01T06:00"),
        (MADRID, 2, "2026-10-25", "2026-10-25T00:00", "2026-10-25T01:00"),
        ("America/Havana", 0, "2025-11-02", "2025-11-02T04:00", "2025-11-02T05:00"),
        (SANTIAGO, 23, "2026-04-04", "2026-04-05T02:00", "2026-04-05T03:00"),
        (ST_JOHNS, 0, "2010-11-07", "2010-11-07T02:30", "2010-11-07T03:30"),
    ],
)
def test_dst_start_hour_that_repeats_begins_the_day_only_the_first_time(
    zone: str, hour: int, day: str, start: str, repeated: str
) -> None:
    local = ZoneInfo(zone)
    first, second = utc(start), utc(repeated)
    result = logical_day(first, local, hour)

    assert first.astimezone(local).time() == second.astimezone(local).time() == time(hour)
    assert result.date == date.fromisoformat(day)
    assert result.start == first
    assert logical_day(second - SECOND, local, hour) == result
    assert logical_day(second, local, hour) == result
    assert logical_day(first - SECOND, local, hour).end == first


def test_day_cut_survives_a_calendar_date_that_the_zone_skipped() -> None:
    apia = ZoneInfo(APIA)
    jump = utc("2011-12-30T10:00")

    assert logical_day(jump - SECOND, apia, 0).date == date(2011, 12, 29)
    assert logical_day(jump, apia, 0).date == date(2011, 12, 31)
    assert logical_day(jump, apia, 4).date == date(2011, 12, 30)
    assert logical_day(jump + 4 * HOUR, apia, 4).date == date(2011, 12, 31)


def test_day_cut_follows_a_user_who_changes_zone() -> None:
    moment = utc("2026-12-24T08:00")

    assert logical_day(moment, ZoneInfo(SANTIAGO), 4).date == date(2026, 12, 24)
    assert logical_day(moment, ZoneInfo("Asia/Tokyo"), 4).date == date(2026, 12, 24)
    assert logical_day(moment, ZoneInfo("America/Los_Angeles"), 4).date == date(2026, 12, 23)
    assert logical_day(moment + 12 * HOUR, ZoneInfo("Asia/Tokyo"), 4).date == date(2026, 12, 25)


@settings(deadline=None, max_examples=400)
@given(moments, zones, hours)
@example(utc("2010-11-07T02:45"), ZoneInfo(ST_JOHNS), 0)
@example(utc("2011-12-30T12:00"), ZoneInfo(APIA), 4)
def test_day_cut_every_moment_belongs_to_exactly_one_day(
    now: datetime, zone: ZoneInfo, hour: int
) -> None:
    day = logical_day(now, zone, hour)
    following = logical_day(day.end, zone, hour)

    assert day.start <= now < day.end
    assert logical_day(day.start, zone, hour) == day
    assert logical_day(day.end - timedelta(microseconds=1), zone, hour) == day
    assert following.start == day.end
    assert following.date > day.date


@settings(deadline=None, max_examples=400)
@given(moments, zones, hours)
def test_day_cut_starts_when_the_local_clock_reaches_the_start_hour(
    now: datetime, zone: ZoneInfo, hour: int
) -> None:
    day = logical_day(now, zone, hour)
    cut = datetime.combine(day.date, time(hour))

    assert day.start.astimezone(zone).replace(tzinfo=None) >= cut
    assert (day.start - SECOND).astimezone(zone).replace(tzinfo=None) < cut
