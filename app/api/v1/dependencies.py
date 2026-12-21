from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncEngine


def get_engine(request: Request) -> AsyncEngine:
    engine = request.app.state.engine
    if not isinstance(engine, AsyncEngine):
        raise TypeError("application engine is not configured")
    return engine


Engine = Annotated[AsyncEngine, Depends(get_engine)]
