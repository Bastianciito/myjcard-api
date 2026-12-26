from sqlalchemy.exc import DBAPIError

LOCK_NOT_AVAILABLE = "55P03"


def violated_sqlstate(error: DBAPIError) -> str | None:
    state = getattr(error.orig, "sqlstate", None)
    return state if isinstance(state, str) else None


def violated_constraint(error: DBAPIError) -> str | None:
    cause = error.orig.__cause__ if error.orig is not None else None
    name = getattr(cause, "constraint_name", None)
    return name if isinstance(name, str) else None


def waited_too_long_for_a_lock(error: DBAPIError) -> bool:
    return violated_sqlstate(error) == LOCK_NOT_AVAILABLE
