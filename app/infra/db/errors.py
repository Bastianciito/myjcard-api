from sqlalchemy.exc import DBAPIError

LOCK_NOT_AVAILABLE = "55P03"
DEADLOCK_DETECTED = "40P01"
QUERY_CANCELED = "57014"


def violated_sqlstate(error: DBAPIError) -> str | None:
    state = getattr(error.orig, "sqlstate", None)
    return state if isinstance(state, str) else None


def violated_constraint(error: DBAPIError) -> str | None:
    cause = error.orig.__cause__ if error.orig is not None else None
    name = getattr(cause, "constraint_name", None)
    return name if isinstance(name, str) else None


def lost_a_wait_for_a_lock(error: DBAPIError) -> bool:
    return violated_sqlstate(error) in {LOCK_NOT_AVAILABLE, DEADLOCK_DETECTED}


def was_canceled(error: DBAPIError) -> bool:
    return violated_sqlstate(error) == QUERY_CANCELED
