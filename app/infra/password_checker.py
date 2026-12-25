import asyncio
from concurrent.futures import ThreadPoolExecutor

import structlog

from app.domain.auth.passwords import CURRENT_COST, UNKNOWN_USER, PasswordHash

logger = structlog.get_logger()


def _parsed(encoded: str | None) -> PasswordHash | None:
    if encoded is None:
        return None
    try:
        return PasswordHash.parse(encoded)
    except ValueError:
        logger.error("auth.password_hash_damaged")
        return None


class PasswordChecker:
    def __init__(self) -> None:
        self._one_at_a_time = ThreadPoolExecutor(max_workers=1, thread_name_prefix="scrypt")

    async def matches(self, password: str, encoded: str | None) -> bool:
        stored = _parsed(encoded)
        checked = UNKNOWN_USER if stored is None else stored
        loop = asyncio.get_running_loop()
        found = await loop.run_in_executor(self._one_at_a_time, checked.matches, password)
        return found and stored is not None

    async def renewed(self, password: str, encoded: str) -> str | None:
        if PasswordHash.parse(encoded).cost == CURRENT_COST:
            return None
        loop = asyncio.get_running_loop()
        return str(await loop.run_in_executor(self._one_at_a_time, PasswordHash.create, password))

    def close(self) -> None:
        self._one_at_a_time.shutdown(wait=False, cancel_futures=True)
