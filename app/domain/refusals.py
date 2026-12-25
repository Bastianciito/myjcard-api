from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum


class RefusalKind(Enum):
    INVALID = "invalid"
    NOT_FOUND = "not_found"
    CONFLICT = "conflict"
    STALE = "stale"


@dataclass(frozen=True, slots=True)
class FieldIssue:
    loc: tuple[str | int, ...]
    msg: str
    type: str


class Refusal(Exception):  # noqa: N818
    def __init__(
        self,
        kind: RefusalKind,
        code: str,
        detail: str,
        issues: Sequence[FieldIssue] = (),
    ) -> None:
        super().__init__(code)
        self.kind = kind
        self.code = code
        self.detail = detail
        self.issues = tuple(issues)


def invalid(code: str, detail: str, issues: Sequence[FieldIssue] = ()) -> Refusal:
    return Refusal(RefusalKind.INVALID, code, detail, issues)


def not_found(code: str, detail: str) -> Refusal:
    return Refusal(RefusalKind.NOT_FOUND, code, detail)


def conflict(code: str, detail: str) -> Refusal:
    return Refusal(RefusalKind.CONFLICT, code, detail)


@dataclass(frozen=True, slots=True)
class Precondition:
    versions: frozenset[str] | None

    def check(self, version: int) -> None:
        if self.versions is not None and f'"{version}"' not in self.versions:
            raise Refusal(
                RefusalKind.STALE,
                "precondition_failed",
                "The resource changed: read it again and repeat the change.",
            )
