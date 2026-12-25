import hashlib
import hmac
import re
import secrets
from datetime import datetime, timedelta

SESSION_BYTES = 32
SESSION_ID = re.compile(r"[A-Za-z0-9_-]{43}")
SESSION_LIFETIME = timedelta(days=30)
SESSION_IDLE_LIFETIME = timedelta(days=14)
SEEN_INTERVAL = timedelta(hours=1)
CSRF_TEXT = b"myjcard csrf token v1"


def new_session_id() -> str:
    return secrets.token_urlsafe(SESSION_BYTES)


def is_session_id(text: str) -> bool:
    return SESSION_ID.fullmatch(text) is not None


def session_digest(session_id: str) -> bytes:
    return hashlib.sha256(session_id.encode()).digest()


def csrf_token(session_id: str) -> str:
    return hmac.new(session_id.encode(), CSRF_TEXT, hashlib.sha256).hexdigest()


def is_csrf_token(session_id: str, candidate: bytes) -> bool:
    return hmac.compare_digest(csrf_token(session_id).encode(), candidate)


def is_session_valid(expires_at: datetime, last_seen_at: datetime, now: datetime) -> bool:
    return now < expires_at and now - last_seen_at < SESSION_IDLE_LIFETIME
