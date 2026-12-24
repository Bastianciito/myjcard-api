from datetime import UTC, datetime, timedelta

from app.domain.scheduling import CardSchedState, CardState, PresetConfig
from fsrs.scheduler import LOWER_BOUNDS_PARAMETERS, UPPER_BOUNDS_PARAMETERS
from hypothesis import strategies as st

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)

steps = st.lists(
    st.timedeltas(min_value=timedelta(microseconds=1), max_value=timedelta(days=40)), max_size=4
).map(tuple)
fsrs_params = st.none() | st.tuples(
    *(
        st.floats(min_value=lower, max_value=upper)
        for lower, upper in zip(LOWER_BOUNDS_PARAMETERS, UPPER_BOUNDS_PARAMETERS, strict=True)
    )
)
moments = st.datetimes(
    min_value=datetime(2000, 1, 1),  # noqa: DTZ001
    max_value=datetime(2100, 1, 1),  # noqa: DTZ001
    timezones=st.just(UTC),
)


@st.composite
def presets(draw: st.DrawFn) -> PresetConfig:
    return PresetConfig(
        learning_steps=draw(steps),
        relearning_steps=draw(steps),
        desired_retention=draw(st.floats(min_value=0.002, max_value=0.999)),
        fsrs_params=draw(fsrs_params),
        maximum_interval=draw(st.integers(1, 30) | st.integers(1, 36_500)),
        enable_fuzz=draw(st.booleans()),
    )


@st.composite
def card_states(draw: st.DrawFn) -> CardSchedState:
    state = draw(st.sampled_from(CardState))
    seed = draw(st.integers(min_value=0, max_value=2**128 - 1))
    if state is CardState.NEW:
        return CardSchedState(fuzz_seed=seed)
    elapsed = st.timedeltas(min_value=timedelta(days=-1), max_value=timedelta(days=20_000))
    in_steps = state is not CardState.REVIEW
    return CardSchedState(
        fuzz_seed=seed,
        state=state,
        step=draw(st.integers(0, 6)) if in_steps else None,
        stability=draw(st.floats(min_value=0.001, max_value=100_000)),
        difficulty=draw(st.floats(min_value=1, max_value=10)),
        interval_days=draw(st.integers(0, 36_500)),
        reps=draw(st.integers(1, 10_000)),
        lapses=draw(st.integers(0, 1_000)),
        last_review=draw(moments) - draw(elapsed),
    )
