from dataclasses import dataclass

from app.domain.queue import LogicalDay, NewCard, StudiedCard
from app.domain.scheduling import CardState

DEFAULT_BATCH_CARDS = 20
MAX_BATCH_CARDS = 50
MAX_BATCH_CHARS = 2_000_000
LEECH_TAG = "leech"


@dataclass(frozen=True, slots=True, kw_only=True)
class BuryRules:
    new: bool
    review: bool
    interday: bool


def warns_of_leech(lapses_before: int, lapses_after: int, threshold: int) -> bool:
    if lapses_after == lapses_before or lapses_after < threshold:
        return False
    return (lapses_after - threshold) % ((threshold + 1) // 2) == 0


def is_buried_with_its_sibling(
    sibling: NewCard | StudiedCard, rules: BuryRules, day: LogicalDay
) -> bool:
    if sibling.is_set_aside(day.date):
        return False
    if isinstance(sibling, NewCard):
        return rules.new
    if not sibling.is_scheduled_in_days or sibling.due >= day.end:
        return False
    return rules.review if sibling.state is CardState.REVIEW else rules.interday


def fits_the_batch(*, used: int, cards: int, size: int) -> bool:
    return cards == 0 or used + size <= MAX_BATCH_CHARS
