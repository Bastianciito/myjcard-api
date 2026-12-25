import unicodedata

MAX_USERNAME_CHARS = 64


class UsernameError(ValueError):
    pass


def normalize_username(username: str) -> str:
    return unicodedata.normalize("NFC", username)


def check_new_username(username: str) -> str:
    normalized = normalize_username(username)
    if not 1 <= len(normalized) <= MAX_USERNAME_CHARS:
        raise UsernameError(f"the username needs 1 to {MAX_USERNAME_CHARS} characters")
    if not normalized.isprintable() or normalized != normalized.strip():
        raise UsernameError("the username cannot hold control characters or outer spaces")
    return normalized
