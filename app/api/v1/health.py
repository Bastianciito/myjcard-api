from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel

from app.api.problems import PROBLEM_MEDIA_TYPE, Problem, ProblemError
from app.api.v1.dependencies import Engine
from app.services.health import is_ready

router = APIRouter(tags=["health"])


class HealthStatus(BaseModel):
    status: Literal["ok"] = "ok"


@router.get(
    "/healthz",
    summary="Liveness probe",
    description="Answers while the process serves HTTP. Needs no authentication.",
)
async def healthz() -> HealthStatus:
    return HealthStatus()


@router.get(
    "/readyz",
    summary="Readiness probe",
    description="Answers once the database is reachable. Needs no authentication.",
    responses={503: {"model": Problem, "content": {PROBLEM_MEDIA_TYPE: {}}}},
)
async def readyz(engine: Engine) -> HealthStatus:
    if not await is_ready(engine):
        raise ProblemError(503, "database_unavailable", "The database is not reachable.")
    return HealthStatus()
