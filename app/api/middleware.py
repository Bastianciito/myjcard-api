from collections.abc import Callable
from contextlib import AbstractContextManager
from time import perf_counter
from uuid import uuid4

import structlog
from fastapi.routing import iter_route_contexts
from starlette.applications import Starlette
from starlette.datastructures import MutableHeaders
from starlette.requests import ClientDisconnect
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.context import RequestLog, current_request_id, current_request_log
from app.api.problems import problem_response

REQUEST_ID_HEADER = "X-Request-ID"

logger = structlog.get_logger()


def _route_template(scope: Scope) -> str | None:
    route = scope.get("route")
    app = scope.get("app")
    if route is None or not isinstance(app, Starlette):
        return None
    for context in iter_route_contexts(app.routes):
        if context.original_route is route:
            return context.path_format
    return None


def _never(_: Scope) -> bool:
    return False


class RequestContextMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        *,
        bind_request: Callable[[str], AbstractContextManager[RequestLog]],
        unlogged: Callable[[Scope], bool] = _never,
    ) -> None:
        self.app = app
        self.bind_request = bind_request
        self.unlogged = unlogged

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = str(uuid4())
        logged = not self.unlogged(scope)
        started_at = perf_counter()
        response: dict[str, int | None] = {"status": None}

        async def send_with_request_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                response["status"] = message["status"]
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = request_id
            await send(message)

        token = current_request_id.set(request_id)
        try:
            with self.bind_request(request_id) as request_log:
                current_request_log.set(request_log)
                try:
                    await self.app(scope, receive, send_with_request_id)
                except ClientDisconnect:
                    logger.info("http.client_left")
                except Exception:
                    http = self._http(scope, None)
                    logger.exception("http.unhandled_exception", http=http)
                    if response["status"] is not None:
                        raise
                    await problem_response(500, "internal_error")(
                        scope, receive, send_with_request_id
                    )
                finally:
                    if logged:
                        duration_ms = round((perf_counter() - started_at) * 1000)
                        http = {
                            **self._http(scope, response["status"]),
                            "duration_ms": duration_ms,
                        }
                        logger.info("http.request", http=http)
        finally:
            current_request_id.reset(token)

    @staticmethod
    def _http(scope: Scope, status: int | None) -> dict[str, object]:
        return {"method": scope["method"], "route": _route_template(scope), "status": status}
