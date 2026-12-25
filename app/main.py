import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI

from app.api.middleware import RequestContextMiddleware
from app.api.problems import ProblemAPI, install_problem_handlers
from app.api.v1.router import router as v1_router
from app.config import Settings, load_settings
from app.infra.db.engine import create_app_engine
from app.infra.db.session import create_session_factory
from app.infra.observability.logging import LogConfig, bind_request, configure_logging
from app.infra.observability.probes import is_container_probe_request
from app.infra.observability.telemetry import Telemetry, configure_telemetry
from app.version import SERVICE_NAME, SERVICE_VERSION

logger = structlog.get_logger()


async def _shutdown_step(step: str, action: Callable[[], Awaitable[object]]) -> None:
    try:
        await action()
    except Exception as error:  # noqa: BLE001
        logger.warning("app.shutdown_failed", step=step, error=type(error).__name__)


async def _dispose_engine(app: FastAPI) -> None:
    await app.state.engine.dispose()


async def _shutdown_telemetry(app: FastAPI) -> None:
    telemetry: Telemetry | None = app.state.telemetry
    if telemetry is not None:
        await asyncio.to_thread(telemetry.shutdown)


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    logger.info("app.started")
    try:
        yield
    finally:
        await _shutdown_step("engine", lambda: _dispose_engine(app))
        await _shutdown_step("telemetry", lambda: _shutdown_telemetry(app))
        logger.info("app.stopped")


def build_api() -> FastAPI:
    app = ProblemAPI(
        title="myjcard API",
        version=SERVICE_VERSION,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=_lifespan,
    )
    install_problem_handlers(app)
    app.include_router(v1_router)
    return app


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved = settings if settings is not None else load_settings()
    configure_logging(
        LogConfig(
            service=SERVICE_NAME,
            version=SERVICE_VERSION,
            env=resolved.env,
            level=resolved.log_level,
        )
    )
    app = build_api()
    engine = create_app_engine(resolved.database_url.get_secret_value())
    app.state.settings = resolved
    app.state.engine = engine
    app.state.session_factory = create_session_factory(engine)
    app.add_middleware(
        RequestContextMiddleware,
        bind_request=bind_request,
        unlogged=is_container_probe_request,
    )
    app.state.telemetry = configure_telemetry(app, engine, resolved)
    return app
