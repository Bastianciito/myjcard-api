from app.infra.observability.redaction import MAX_SCRUB_CHARS


def with_space_before_the_cap(text: str) -> str:
    filled = text * (MAX_SCRUB_CHARS // len(text) + 1)
    return f"{filled[: MAX_SCRUB_CHARS - 1]} {filled}"
