from typing import Annotated
from uuid import UUID

from fastapi import Path, Query

EntityId = Annotated[UUID, Path(description="Resource identifier (UUID).")]
PageLimit = Annotated[int, Query(ge=1, le=200, description="Maximum number of items.")]
