import re
from dataclasses import dataclass
from uuid import UUID

TOKEN_PUBLIC_ID = re.compile(r"[0-9A-Za-z]{1,22}")


@dataclass(frozen=True, slots=True)
class Principal:
    user_id: UUID
    token_public_id: str | None = None

    def __post_init__(self) -> None:
        if self.token_public_id is not None and not TOKEN_PUBLIC_ID.fullmatch(self.token_public_id):
            raise ValueError("the public id of a token has 1 to 22 letters or digits")

    def __str__(self) -> str:
        user = f"user:{self.user_id}"
        return user if self.token_public_id is None else f"{user}|pat:{self.token_public_id}"
