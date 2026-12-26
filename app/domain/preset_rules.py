import math
from collections.abc import Sequence
from enum import StrEnum

from fsrs.scheduler import LOWER_BOUNDS_PARAMETERS, UPPER_BOUNDS_PARAMETERS

MAX_DAILY_LIMIT = 9999
MAX_STEPS = 10
MAX_STEP_SECONDS = 365 * 24 * 60 * 60
LOWEST_RETENTION = 0.70
HIGHEST_RETENTION = 0.99
LONGEST_INTERVAL_DAYS = 36_500
MAX_LEECH_THRESHOLD = 9999
FSRS_PARAMETER_COUNT = len(LOWER_BOUNDS_PARAMETERS)


MAX_PRESETS = 100


class Algorithm(StrEnum):
    FSRS = "fsrs"
    SM2 = "sm2"


class LeechAction(StrEnum):
    TAG_ONLY = "tag_only"
    SUSPEND = "suspend"


class NewOrder(StrEnum):
    SEQUENTIAL = "sequential"


def check_fsrs_parameters(parameters: Sequence[float]) -> None:
    if len(parameters) != FSRS_PARAMETER_COUNT:
        raise ValueError(f"FSRS needs {FSRS_PARAMETER_COUNT} parameters")
    bounds = zip(parameters, LOWER_BOUNDS_PARAMETERS, UPPER_BOUNDS_PARAMETERS, strict=True)
    for position, (value, lowest, highest) in enumerate(bounds):
        if not math.isfinite(value) or not lowest <= value <= highest:
            raise ValueError(f"parameter {position} must be from {lowest} to {highest}")
