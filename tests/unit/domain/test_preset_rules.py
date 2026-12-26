import math

import pytest
from app.domain.preset_rules import FSRS_PARAMETER_COUNT, check_fsrs_parameters
from fsrs.scheduler import DEFAULT_PARAMETERS, LOWER_BOUNDS_PARAMETERS, UPPER_BOUNDS_PARAMETERS


def test_ac_wp106_the_parameters_of_the_library_and_its_bounds_are_accepted() -> None:
    assert FSRS_PARAMETER_COUNT == 21
    for parameters in (DEFAULT_PARAMETERS, LOWER_BOUNDS_PARAMETERS, UPPER_BOUNDS_PARAMETERS):
        check_fsrs_parameters(parameters)


@pytest.mark.parametrize("count", [0, 17, 19, 20, 22])
def test_ac_wp106_a_wrong_number_of_fsrs_parameters_is_refused(count: int) -> None:
    with pytest.raises(ValueError, match="21 parameters"):
        check_fsrs_parameters([1.0] * count)


@pytest.mark.parametrize("position", range(21))
@pytest.mark.parametrize("wrong", ["below", "above", "nan", "infinite"])
def test_ac_wp106_an_fsrs_parameter_out_of_the_bounds_of_the_library_is_refused(
    position: int, wrong: str
) -> None:
    values = {
        "below": math.nextafter(LOWER_BOUNDS_PARAMETERS[position], -math.inf),
        "above": math.nextafter(UPPER_BOUNDS_PARAMETERS[position], math.inf),
        "nan": math.nan,
        "infinite": math.inf,
    }
    parameters = list(DEFAULT_PARAMETERS)
    parameters[position] = values[wrong]

    with pytest.raises(ValueError, match=f"parameter {position} "):
        check_fsrs_parameters(parameters)
