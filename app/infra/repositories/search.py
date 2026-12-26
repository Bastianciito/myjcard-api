import operator
from collections.abc import Mapping
from uuid import UUID

from sqlalchemy import ColumnExpressionArgument, exists, false, func, not_, or_, select
from sqlalchemy.sql.elements import ColumnElement

from app.domain.markup import UUID as MEDIA_ID
from app.domain.scheduling import CardState
from app.domain.search import (
    Comparison,
    Condition,
    HasMedia,
    InDeck,
    IsInState,
    LapsesAre,
    MediaKind,
    OfNoteType,
    StudyState,
    Tagged,
    Term,
    TextContains,
)
from app.infra.db.study_models import CardRow, DeckRow, NoteRow, NoteTypeRow
from app.infra.repositories.decks import Window, in_study, learning_due, review_due, subtree

UNESCAPED = r"(^|[^\\])(\\\\)*"
MEDIA_PATTERNS = {
    MediaKind.IMAGE: rf"{UNESCAPED}!\[([^\[\]\n\\]|\\.)*\]\(media:{MEDIA_ID}\)",
    MediaKind.AUDIO: rf"{UNESCAPED}\[audio\]\(media:{MEDIA_ID}\)",
}
COMPARISONS = {
    Comparison.MORE: operator.gt,
    Comparison.AT_LEAST: operator.ge,
    Comparison.LESS: operator.lt,
    Comparison.AT_MOST: operator.le,
    Comparison.EQUAL: operator.eq,
    Comparison.DIFFERENT: operator.ne,
}
LIKE_SPECIALS = str.maketrans({"\\": "\\\\", "%": "\\%", "_": "\\_"})


def _has_card(*conditions: ColumnExpressionArgument[bool]) -> ColumnElement[bool]:
    return exists().where(CardRow.note_id == NoteRow.id, *conditions)


def _in_state(state: StudyState, window: Window) -> ColumnElement[bool]:
    match state:
        case StudyState.NEW:
            return _has_card(CardRow.state == CardState.NEW.value)
        case StudyState.SUSPENDED:
            return _has_card(CardRow.suspended)
        case StudyState.DUE:
            return _has_card(*in_study(window), or_(learning_due(window), review_due(window)))


def _has_media(kind: MediaKind) -> ColumnElement[bool]:
    values = func.jsonb_each_text(NoteRow.fields).table_valued("key", "value")
    return exists(select(values.c.key).where(values.c.value.regexp_match(MEDIA_PATTERNS[kind])))


def _matches(  # noqa: PLR0911
    term: Term, user_id: UUID, window: Window, deck_paths: Mapping[InDeck, str | None]
) -> ColumnElement[bool]:
    match term:
        case TextContains(text):
            return NoteRow.sort_field.ilike(f"%{text.translate(LIKE_SPECIALS)}%", escape="\\")
        case InDeck():
            path = deck_paths[term]
            if path is None:
                return false()
            return _has_card(CardRow.deck_id.in_(select(DeckRow.id).where(*subtree(user_id, path))))
        case Tagged(tag):
            return NoteRow.tags.contains([tag])
        case OfNoteType(name):
            named = select(NoteTypeRow.id).where(
                NoteTypeRow.user_id == user_id, NoteTypeRow.name == name
            )
            return NoteRow.note_type_id.in_(named)
        case IsInState(state):
            return _in_state(state, window)
        case HasMedia(kind):
            return _has_media(kind)
        case LapsesAre(comparison, count):
            return _has_card(COMPARISONS[comparison](CardRow.lapses, count))


def search_clause(
    condition: Condition,
    user_id: UUID,
    window: Window,
    deck_paths: Mapping[InDeck, str | None],
) -> ColumnElement[bool]:
    clause = _matches(condition.term, user_id, window, deck_paths)
    return not_(clause) if condition.negated else clause
