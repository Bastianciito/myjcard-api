from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from starlette.exceptions import HTTPException
from starlette.types import Message, Receive

from app.api.access import authenticate, check_origin

type Handler = Callable[[Request], Coroutine[Any, Any, Response]]

MAX_BODY_BYTES = 1024 * 1024
MAX_LOGIN_BODY_BYTES = 4 * 1024
UNREADABLE_BODY = {"type": "json_invalid", "loc": ("body",), "msg": "JSON decode error"}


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
                return await handle(Request(request.scope, receive))
            except HTTPException as error:
                if error.status_code == 400 and error.__cause__ is not None:
                    raise RequestValidationError([UNREADABLE_BODY]) from None
                raise

        return handle_admitted


class SecuredRoute(LimitedRoute):
    async def admit(self, request: Request) -> None:
        request.state.access = await authenticate(request)


class LoginRoute(LimitedRoute):
    max_body_bytes = MAX_LOGIN_BODY_BYTES

    async def admit(self, request: Request) -> None:
        check_origin(request)
