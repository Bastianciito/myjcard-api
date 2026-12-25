from pathlib import Path

import pytest
from app.infra.timezones import current_time_zones
from app.services.accounts import TimeZoneError, check_time_zone


@pytest.mark.parametrize("name", ["UTC", "America/Santiago", "America/Argentina/Buenos_Aires"])
def test_ac_wp008_current_time_zones_are_accepted(name: str) -> None:
    assert check_time_zone(name) == name


@pytest.mark.parametrize(
    "name", ["America/Buenos_Aires", "localtime", "Factory", "GMT", "", "utc", "../zone.tab"]
)
def test_ac_wp008_old_and_unknown_time_zones_are_refused(name: str) -> None:
    with pytest.raises(TimeZoneError, match="use the current one"):
        check_time_zone(name)


def test_ac_wp008_missing_time_zone_data_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="install the time zone data"):
        current_time_zones((str(tmp_path),))
