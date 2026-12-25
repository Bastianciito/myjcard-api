from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker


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


Engine = Annotated[AsyncEngine, Depends(get_engine)]
Session = Annotated[AsyncSession, Depends(get_session)]
