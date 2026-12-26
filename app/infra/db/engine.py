from sqlalchemy.ext.asyncio import AsyncEngine, async_engine_from_config, create_async_engine
from sqlalchemy.pool import NullPool

POOL_SIZE = 10
MAX_OVERFLOW = 5
CONNECT_TIMEOUT_SECONDS = 5
LOCK_TIMEOUT = "5s"
LOCK_TIMEOUT_STATEMENT = f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'"


def create_app_engine(url: str) -> AsyncEngine:
    return create_async_engine(
        url,
        pool_size=POOL_SIZE,
        max_overflow=MAX_OVERFLOW,
        pool_pre_ping=True,
        hide_parameters=True,
        connect_args={
            "timeout": CONNECT_TIMEOUT_SECONDS,
            "server_settings": {"lock_timeout": LOCK_TIMEOUT},
        },
    )


def create_job_engine(url: str) -> AsyncEngine:
    return create_async_engine(
        url,
        poolclass=NullPool,
        hide_parameters=True,
        connect_args={"timeout": CONNECT_TIMEOUT_SECONDS},
    )


def create_migration_engine(url: str) -> AsyncEngine:
    return async_engine_from_config(
        {"sqlalchemy.url": url},
        prefix="sqlalchemy.",
        poolclass=NullPool,
        hide_parameters=True,
        connect_args={"timeout": CONNECT_TIMEOUT_SECONDS},
    )
