from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager

import structlog
from sqlalchemy.exc import IntegrityError

from app.domain.refusals import Refusal, conflict, invalid
from app.infra.db.errors import violated_constraint, violated_sqlstate

CONFLICTING_SQLSTATES = frozenset({"23001", "23503", "23505"})
CHECK_VIOLATION = "23514"

logger = structlog.get_logger()


def _last_resort(sqlstate: str | None) -> Refusal | None:
    if sqlstate in CONFLICTING_SQLSTATES:
        return conflict("conflict", "The change conflicts with the stored data.")
    if sqlstate == CHECK_VIOLATION:
        return invalid("validation_error", "The request is not valid.")
    return None


@contextmanager
def refusing(refusals: Mapping[str, Callable[[], Refusal]]) -> Iterator[None]:
    try:
        yield
    except IntegrityError as error:
        constraint, sqlstate = violated_constraint(error), violated_sqlstate(error)
        known = refusals.get(constraint or "")
        refusal = known() if known else _last_resort(sqlstate)
        if refusal is None:
            raise
        logger.info("db.change_refused", sqlstate=sqlstate, constraint=constraint)
        raise refusal from None
