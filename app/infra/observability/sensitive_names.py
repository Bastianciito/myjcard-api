import re

REDACTED = "[REDACTED]"
TRUNCATED = "[TRUNCATED]"
NOT_LETTER_OR_DIGIT = re.compile(r"[\W_]++")
SENSITIVE_NAME_PARTS = (
    "authorization",
    "cookie",
    "password",
    "passwd",
    "pwd",
    "passphrase",
    "secret",
    "token",
    "apikey",
    "accesskey",
    "authkey",
    "xauth",
    "session",
    "credential",
    "privatekey",
    "csrf",
    "bearer",
    "jwt",
    "inputvalue",
)
SENSITIVE_NAMES = frozenset({"pat", "auth", "sid", "fields", "notefields"})


def _normalized_name(name: str) -> str:
    return NOT_LETTER_OR_DIGIT.sub("", name.lower())


def is_sensitive(name: str) -> bool:
    normalized = _normalized_name(name)
    return normalized in SENSITIVE_NAMES or any(part in normalized for part in SENSITIVE_NAME_PARTS)
