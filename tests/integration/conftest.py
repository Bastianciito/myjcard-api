import gc
import io
import os
import secrets
import time
import warnings
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, closing
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import docker
import pytest
from alembic import command
from alembic.config import Config
from app import main
from app.config import Settings
from docker.errors import DockerException, ImageNotFound
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
from testcontainers.core.config import testcontainers_config
from testcontainers.core.container import DockerContainer

from tests.integration.accounts import delete_accounts
from tests.integration.api import Api, signed_in

REPO_ROOT = Path(__file__).resolve().parents[2]
IMAGE_VARIABLE = "MYJCARD_TEST_DB_IMAGE"
LOOPBACK = "127.0.0.1"
DEFAULT_IMAGE = "myjcard-db:test"
DESKTOP_SOCKET = Path.home() / ".docker" / "run" / "docker.sock"
LINUX_SOCKET = Path("/var/run/docker.sock")
READY_TIMEOUT_SECONDS = 90
UNCONNECTED_UNIX_SOCKET = r"unclosed <socket\.socket fd=\d+, family=1, type=1, proto=0>"
BUILD_HINT = "build it with `just check` in platform/db (myjcard-db) or set {variable}"
RYUK_IMAGE = (
    "testcontainers/ryuk:0.8.1"
    "@sha256:bf3f74a47dee0acda89aba4b2fc9c7fdcf994a084db02a2d06566f07baae022e"
)
ROLES = (
    "postgres",
    "myjcard_owner",
    "myjcard_app",
    "myjcard_ro",
    "myjcard_backup",
    "myjcard_metrics",
)


@dataclass(frozen=True)
class DatabaseServer:
    host: str
    port: int
    passwords: dict[str, str]

    def url(self, role: str) -> str:
        return f"postgresql+asyncpg://{role}:{self.passwords[role]}@{self.host}:{self.port}/myjcard"


def _use_docker_desktop_socket() -> None:
    if "DOCKER_HOST" in os.environ or LINUX_SOCKET.exists() or not DESKTOP_SOCKET.exists():
        return
    os.environ["DOCKER_HOST"] = f"unix://{DESKTOP_SOCKET}"
    os.environ.setdefault("TESTCONTAINERS_DOCKER_SOCKET_OVERRIDE", str(LINUX_SOCKET))


def _image_problem(image: str) -> str | None:
    try:
        with closing(docker.from_env()) as client:
            client.images.get(image)
    except ImageNotFound:
        hint = BUILD_HINT.format(variable=IMAGE_VARIABLE)
        return f"database image {image} is missing: {hint}"
    except DockerException as error:
        return f"Docker is not reachable: {error}"
    return None


def _require_image(image: str) -> None:
    gc.collect()
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", UNCONNECTED_UNIX_SOCKET, ResourceWarning)
        problem = _image_problem(image)
        gc.collect()
    if problem is not None:
        pytest.fail(problem, pytrace=False)


def _wait_until_ready(container: DockerContainer) -> None:
    probe = ["pg_isready", "-h", "127.0.0.1", "-U", "myjcard_app", "-d", "myjcard"]
    deadline = time.monotonic() + READY_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if container.exec(probe).exit_code == 0:
            return
        time.sleep(0.5)
    pytest.fail("database container did not become ready", pytrace=False)


@pytest.fixture(scope="session")
def database_server() -> Iterator[DatabaseServer]:
    _use_docker_desktop_socket()
    testcontainers_config.ryuk_image = RYUK_IMAGE
    image = os.environ.get(IMAGE_VARIABLE, DEFAULT_IMAGE)
    _require_image(image)
    passwords = {role: secrets.token_urlsafe(24) for role in ROLES}
    container = (
        DockerContainer(image)
        .with_env("POSTGRES_PASSWORD", passwords["postgres"])
        .with_env("MYJCARD_OWNER_PASSWORD", passwords["myjcard_owner"])
        .with_env("MYJCARD_APP_PASSWORD", passwords["myjcard_app"])
        .with_env("MYJCARD_RO_PASSWORD", passwords["myjcard_ro"])
        .with_env("MYJCARD_BACKUP_PASSWORD", passwords["myjcard_backup"])
        .with_env("MYJCARD_METRICS_PASSWORD", passwords["myjcard_metrics"])
        .with_env("PG_ALLOWED_CIDR", "samenet")
    )
    cast("dict[str, object]", container.ports)["5432/tcp"] = (LOOPBACK, None)
    with container:
        _wait_until_ready(container)
        yield DatabaseServer(
            host=LOOPBACK,
            port=int(container.get_exposed_port(5432)),
            passwords=passwords,
        )


@pytest.fixture
def migrations_environment(
    database_server: DatabaseServer, isolated_environment: Path, monkeypatch: pytest.MonkeyPatch
) -> DatabaseServer:
    monkeypatch.setenv("MYJCARD_ENV", "ci")
    monkeypatch.setenv("MYJCARD_MIGRATIONS_DATABASE_URL", database_server.url("myjcard_owner"))
    return database_server


def alembic_config(script_location: Path | None = None) -> Config:
    config = Config(str(REPO_ROOT / "alembic.ini"))
    if script_location is not None:
        config.set_main_option("script_location", str(script_location))
    return config


@pytest.fixture(scope="session")
def migrated_database(database_server: DatabaseServer) -> DatabaseServer:
    with pytest.MonkeyPatch.context() as environment:
        environment.setenv("MYJCARD_ENV", "ci")
        environment.setenv("MYJCARD_MIGRATIONS_DATABASE_URL", database_server.url("myjcard_owner"))
        command.upgrade(alembic_config(), "head")
    return database_server


@asynccontextmanager
async def rolled_back_sessions(url: str) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            transaction = await connection.begin()
            try:
                yield async_sessionmaker(
                    connection, expire_on_commit=False, join_transaction_mode="create_savepoint"
                )
            finally:
                await transaction.rollback()
    finally:
        await engine.dispose()


@pytest.fixture
async def session_factory(
    migrated_database: DatabaseServer,
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    async with rolled_back_sessions(migrated_database.url("myjcard_app")) as sessions:
        yield sessions


@pytest.fixture
def database_app(
    settings: Settings,
    migrated_database: DatabaseServer,
    session_factory: async_sessionmaker[AsyncSession],
) -> FastAPI:
    url = type(settings.database_url)(migrated_database.url("myjcard_app"))
    app = main.create_app(settings.model_copy(update={"database_url": url}))
    app.state.session_factory = session_factory
    return app


@pytest.fixture
async def api(log_stream: io.StringIO, database_app: FastAPI) -> AsyncIterator[Api]:
    async with signed_in(database_app) as signed:
        yield signed


@pytest.fixture
async def shared_api(
    settings: Settings, migrated_database: DatabaseServer, log_stream: io.StringIO
) -> AsyncIterator[Api]:
    url = type(settings.database_url)(migrated_database.url("myjcard_app"))
    owner = migrated_database.url("myjcard_owner")
    await delete_accounts(owner)
    try:
        app = main.create_app(settings.model_copy(update={"database_url": url}))
        async with signed_in(app) as signed:
            yield signed
    finally:
        await delete_accounts(owner)
