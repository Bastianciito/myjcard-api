import asyncio
import sys

from alembic import context
from app.config import load_migration_settings
from app.infra.db.base import SCHEMA
from app.infra.db.engine import LOCK_TIMEOUT_STATEMENT, create_migration_engine
from app.infra.db.ltree import Ltree
from app.infra.db.study_models import DeckRow
from app.infra.observability.logging import LogConfig, configure_logging
from app.version import SERVICE_NAME, SERVICE_VERSION
from sqlalchemy.dialects.postgresql.base import ischema_names
from sqlalchemy.engine import Connection

ischema_names["ltree"] = Ltree


def include_name(name: str | None, type_: str, _parent_names: object) -> bool:
    return name == SCHEMA if type_ == "schema" else True


def run_in_transaction() -> None:
    with context.begin_transaction():
        context.execute(LOCK_TIMEOUT_STATEMENT)
        context.run_migrations()


def run_offline(url: str) -> None:
    context.configure(
        url=url,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        target_metadata=DeckRow.metadata,
        version_table_schema=SCHEMA,
        include_schemas=True,
        include_name=include_name,
    )
    run_in_transaction()


def run_on_connection(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=DeckRow.metadata,
        version_table_schema=SCHEMA,
        include_schemas=True,
        include_name=include_name,
    )
    run_in_transaction()


async def run_online(url: str) -> None:
    engine = create_migration_engine(url)
    try:
        async with engine.connect() as connection:
            await connection.run_sync(run_on_connection)
    finally:
        await engine.dispose()


def main() -> None:
    settings = load_migration_settings()
    configure_logging(
        LogConfig(
            service=SERVICE_NAME,
            version=SERVICE_VERSION,
            env=settings.env,
            level=settings.log_level,
        ),
        stream=sys.stderr if context.is_offline_mode() else sys.stdout,
    )
    url = settings.migrations_database_url.get_secret_value()
    if context.is_offline_mode():
        run_offline(url)
    else:
        asyncio.run(run_online(url))


main()
