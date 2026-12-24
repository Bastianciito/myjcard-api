from collections.abc import Mapping
from enum import StrEnum

MAX_SOURCE_CHARS = 20_000
MAX_FIELDS = 50
MAX_SIDE_CHARS = 1_000_000


class CardLimitCode(StrEnum):
    FIELD_TOO_LONG = "field_too_long"
    TOO_MANY_FIELDS = "too_many_fields"
    TEMPLATE_TOO_LONG = "template_too_long"
    CARD_TOO_LARGE = "card_too_large"


class CardLimitError(ValueError):
    def __init__(self, code: CardLimitCode, *, field: str | None = None) -> None:
        super().__init__(code.value)
        self.code = code
        self.field = field


def check_fields(fields: Mapping[str, str]) -> None:
    if len(fields) > MAX_FIELDS:
        raise CardLimitError(CardLimitCode.TOO_MANY_FIELDS)
    for name, value in fields.items():
        if len(value) > MAX_SOURCE_CHARS:
            raise CardLimitError(CardLimitCode.FIELD_TOO_LONG, field=name)


def check_template_source(source: str) -> None:
    if len(source) > MAX_SOURCE_CHARS:
        raise CardLimitError(CardLimitCode.TEMPLATE_TOO_LONG)
