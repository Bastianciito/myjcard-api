from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager

import structlog
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.domain.refusals import Refusal, conflict, invalid
from app.infra.db.errors import (
    violated_constraint,
    violated_sqlstate,
    waited_too_long_for_a_lock,
)

CONFLICTING_SQLSTATES = frozenset({"23001", "23503", "23505"})
CHECK_VIOLATION = "23514"

DatabaseFailure = DBAPIError

logger = structlog.get_logger()


def lock_wait_refusal(error: Exception) -> Refusal | None:
    if not isinstance(error, DBAPIError) or not waited_too_long_for_a_lock(error):
        return None
    logger.info("db.lock_timeout")
    return conflict("conflict", "Another change is still running: try again.")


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
