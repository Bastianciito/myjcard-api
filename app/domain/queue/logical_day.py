from bisect import bisect_left
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo

ONE_DATE = timedelta(days=1)
SECOND = timedelta(seconds=1)


@dataclass(frozen=True, slots=True, kw_only=True)
class LogicalDay:
    date: date
    start: datetime
    end: datetime


def logical_day(now: datetime, zone: tzinfo, day_start_hour: int) -> LogicalDay:
    if now.utcoffset() is None:
        raise ValueError("now must have a time zone")
    if not 0 <= day_start_hour <= 23:
        raise ValueError("day_start_hour must be from 0 to 23")
    moment = now.astimezone(UTC)
    today = moment.astimezone(zone).date()
    while start_of(today, zone, day_start_hour) > moment:
        today -= ONE_DATE
    while start_of(today + ONE_DATE, zone, day_start_hour) <= moment:
        today += ONE_DATE
    return LogicalDay(
        date=today,
        start=start_of(today, zone, day_start_hour),
        end=start_of(today + ONE_DATE, zone, day_start_hour),
    )


def start_of(day: date, zone: tzinfo, hour: int) -> datetime:
    wall = datetime.combine(day, time(hour))
    with_offset_before = wall.replace(tzinfo=zone, fold=0).astimezone(UTC)
    with_offset_after = wall.replace(tzinfo=zone, fold=1).astimezone(UTC)
    if with_offset_before <= with_offset_after:
        return with_offset_before
    return clock_jump_over(wall, zone, with_offset_after, with_offset_before)


def clock_jump_over(
    wall: datetime, zone: tzinfo, not_after: datetime, not_before: datetime
) -> datetime:
    def is_past_the_wall_time(seconds: int) -> bool:
        local = (not_after + seconds * SECOND).astimezone(zone)
        return local.replace(tzinfo=None) >= wall

    seconds = range((not_before - not_after) // SECOND)
    return not_after + bisect_left(seconds, x=True, key=is_past_the_wall_time) * SECOND
