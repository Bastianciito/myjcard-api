from pathlib import Path
from zoneinfo import TZPATH

ZONE_TABLE = "zone.tab"
UTC_NAME = "UTC"


def current_time_zones(paths: tuple[str, ...] = TZPATH) -> frozenset[str]:
    for path in paths:
        table = Path(path) / ZONE_TABLE
        if table.is_file():
            rows = table.read_text(encoding="utf-8").splitlines()
            names = {row.split("\t")[2] for row in rows if row and not row.startswith("#")}
            return frozenset(names | {UTC_NAME})
    raise FileNotFoundError(f"{ZONE_TABLE} is missing: install the time zone data")
