from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.api.access import Access
from app.api.problems import ProblemError
from app.domain.auth.scopes import Scope


def get_engine(request: Request) -> AsyncEngine:
    engine = request.app.state.engine
    if not isinstance(engine, AsyncEngine):
        raise TypeError("application engine is not configured")
    return engine


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    factory = request.app.state.session_factory
    if not isinstance(factory, async_sessionmaker):
        raise TypeError("application session factory is not configured")
    async with factory() as session:
        yield session


def get_access(request: Request) -> Access:
    access = getattr(request.state, "access", None)
    if not isinstance(access, Access):
        raise TypeError("the route does not check who calls it: use SecuredRoute")
    return access


@dataclass(frozen=True, slots=True)
class RequireScope:
    scope: Scope

    def __call__(self, access: "CallerAccess") -> Access:
        if self.scope not in access.scopes:
            raise ProblemError(403, "insufficient_scope", f"The token needs {self.scope.value}.")
        return access


def require_scope(scope: Scope) -> Any:
    return Depends(RequireScope(scope))


def require_web_session(access: "CallerAccess") -> Access:
    if access.session_id is None:
        raise ProblemError(403, "insufficient_scope", "Only the web session can do this.")
    return access


CallerAccess = Annotated[Access, Depends(get_access)]
WebAccess = Annotated[Access, Depends(require_web_session)]
Engine = Annotated[AsyncEngine, Depends(get_engine)]
Session = Annotated[AsyncSession, Depends(get_session)]
