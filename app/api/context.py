from contextvars import ContextVar
from typing import Protocol

from app.domain.principal import Principal


class RequestLog(Protocol):
    principal: Principal | None


current_request_id: ContextVar[str | None] = ContextVar("current_request_id", default=None)
current_request_log: ContextVar[RequestLog] = ContextVar("current_request_log")


def bind_principal(principal: Principal) -> None:
    current_request_log.get().principal = principal
