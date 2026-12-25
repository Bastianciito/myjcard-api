import json
from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import Request, Response
from fastapi.routing import APIRoute
from starlette.exceptions import HTTPException
from starlette.requests import ClientDisconnect
from starlette.types import Message, Receive

from app.api.access import authenticate, check_origin

type Handler = Callable[[Request], Coroutine[Any, Any, Response]]

MAX_BODY_BYTES = 1024 * 1024
MAX_LOGIN_BODY_BYTES = 4 * 1024


def limited(receive: Receive, max_bytes: int) -> Receive:
    received = 0

    async def receive_within_the_limit() -> Message:
        nonlocal received
        message = await receive()
        received += len(message.get("body", b""))
        if received > max_bytes:
            raise HTTPException(413)
        return message

    return receive_within_the_limit


class JsonRequest(Request):
    async def json(self) -> Any:
        try:
            return await super().json()
        except json.JSONDecodeError:
            raise
        except (ValueError, RecursionError):
            raise json.JSONDecodeError("unreadable text", "", 0) from None


class LimitedRoute(APIRoute):
    max_body_bytes = MAX_BODY_BYTES

    async def admit(self, request: Request) -> None:
        raise NotImplementedError

    def get_route_handler(self) -> Handler:
        handle = super().get_route_handler()

        async def handle_admitted(request: Request) -> Response:
            await self.admit(request)
            receive = limited(request.receive, self.max_body_bytes)
            try:
                return await handle(JsonRequest(request.scope, receive))
            except HTTPException as error:
                if isinstance(error.__cause__, ClientDisconnect):
                    raise error.__cause__ from None
                raise

        return handle_admitted


class SecuredRoute(LimitedRoute):
    async def admit(self, request: Request) -> None:
        request.state.access = await authenticate(request)


class LoginRoute(LimitedRoute):
    max_body_bytes = MAX_LOGIN_BODY_BYTES

    async def admit(self, request: Request) -> None:
        check_origin(request)
